from datetime import UTC, datetime

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.actions.models import (
    ActionEvent,
    ActionPayload,
    ActionRecord,
    ActionRequest,
    AdversarialAssessment,
    DraftAttempt,
    EvidenceSnapshot,
    OutboxRecord,
)
from app.actions.policy import (
    TARGETS,
    digest,
    evidence_digest,
    gate_reasons,
    proposal_key,
    render_payload,
    risk_for,
)
from app.ledger import LedgerError
from app.models import Action


class ActionError(LedgerError):
    pass


class ActionConflict(ActionError):
    pass


class ActionStore:
    def __init__(self, state):
        self.state = state

    def _source(self, connection, run_id):
        parent = (
            connection.cursor(row_factory=dict_row)
            .execute(
                "SELECT s.* FROM verity.retry_sessions s JOIN verity.retry_attempts a "
                "ON a.session_id=s.id WHERE a.run_id=%s FOR SHARE OF s",
                (run_id,),
            )
            .fetchone()
        )
        found = connection.execute(
            "SELECT id FROM verity.runs WHERE id=%s FOR SHARE", (run_id,)
        ).fetchone()
        if found is None:
            raise ActionError("Action source run was not found")
        return EvidenceSnapshot(
            analysis=self.state.get(run_id),
            review=self.state.get_review(run_id),
            retry_session=parent,
        )

    def load_source(self, run_id):
        try:
            with self.state._connect() as connection:
                return self._source(connection, run_id)
        except psycopg.Error:
            raise ActionError("Action evidence could not be read") from None

    def _record(self, connection, row):
        if row is None:
            return None
        events = connection.execute(
            "SELECT record FROM verity.action_events WHERE action_id=%s ORDER BY event_index",
            (row["id"],),
        ).fetchall()
        record = ActionRecord(
            action=row["record"],
            request=row["request"],
            draft_attempt=row["draft_attempt"],
            adversarial=row["adversarial"],
            evidence_sha256=row["evidence_sha256"],
            payload_sha256=row["payload_sha256"],
            provider_mode=row["provider_mode"],
            created_at=row["created_at"],
            outbox=OutboxRecord(
                action_id=row["id"],
                state=row["state"],
                version=row["version"],
                updated_at=row["updated_at"],
            ),
            events=[item[0] for item in events],
        )
        if (
            digest(record.action.payload) != record.payload_sha256
            or record.action.risk_tier != risk_for(record.request)
            or (record.action.payload["audience"], record.action.payload["financial_impact"])
            != TARGETS[record.request.target]
        ):
            raise ActionError("Saved action payload or risk policy failed its integrity check")
        return record

    def _row(self, connection, action_id, *, lock=False):
        return (
            connection.cursor(row_factory=dict_row)
            .execute(
                "SELECT a.*,o.state,o.version,o.updated_at FROM verity.actions a "
                "JOIN verity.outbox o ON o.action_id=a.id WHERE a.id=%s"
                + (" FOR UPDATE OF a,o" if lock else " FOR SHARE OF a,o"),
                (action_id,),
            )
            .fetchone()
        )

    def get(self, action_id):
        try:
            with self.state._connect() as connection:
                return self._record(connection, self._row(connection, action_id))
        except psycopg.Error:
            raise ActionError("Action could not be loaded") from None

    def by_key(self, key):
        try:
            with self.state._connect() as connection:
                row = connection.execute(
                    "SELECT id FROM verity.actions WHERE proposal_key=%s", (key,)
                ).fetchone()
                return self._record(connection, self._row(connection, row[0])) if row else None
        except psycopg.Error:
            raise ActionError("Existing action could not be loaded") from None

    def list(self, *, run_id=None):
        try:
            with self.state._connect() as connection:
                rows = connection.execute(
                    "SELECT id FROM verity.actions "
                    + ("WHERE run_id=%s " if run_id else "")
                    + "ORDER BY created_at,id",
                    (run_id,) if run_id else (),
                ).fetchall()
                return [self._record(connection, self._row(connection, row[0])) for row in rows]
        except psycopg.Error:
            raise ActionError("Outbox could not be loaded") from None

    def _check_supersedes(self, connection, request, source):
        if request.supersedes_action_id is None:
            return
        row = self._row(connection, request.supersedes_action_id)
        previous = self._record(connection, row)
        if (
            previous is None
            or previous.action.gate_result != "blocked"
            or previous.action.run_id == source.analysis.run.id
        ):
            raise ActionError(
                "Only a blocked action from an earlier retry attempt can be superseded"
            )
        parent = connection.execute(
            "SELECT session_id,attempt_index FROM verity.retry_attempts WHERE run_id=%s",
            (previous.action.run_id,),
        ).fetchone()
        current = connection.execute(
            "SELECT attempt_index FROM verity.retry_attempts WHERE run_id=%s",
            (source.analysis.run.id,),
        ).fetchone()
        if (
            source.retry_session is None
            or parent is None
            or current is None
            or parent[0] != source.retry_session.id
            or parent[1] >= current[0]
            or previous.request.kind != request.kind
            or previous.request.target != request.target
            or previous.request.cadence != request.cadence
        ):
            raise ActionError(
                "Corrected actions must retain their retry family, kind and destination"
            )

    def create(self, run_id, request, draft_attempt, adversarial, expected_source_sha, *, mode):
        request = ActionRequest.model_validate(request.model_dump())
        draft_attempt = DraftAttempt.model_validate(draft_attempt.model_dump())
        adversarial = (
            AdversarialAssessment.model_validate(adversarial.model_dump()) if adversarial else None
        )
        key = proposal_key(run_id, request, expected_source_sha)
        try:
            with self.state._connect() as connection:
                connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (key,))
                source = self._source(connection, run_id)
                if source.analysis.provider_mode != mode:
                    raise ActionError("Fixture and live action modes cannot be mixed")
                if evidence_digest(source) != expected_source_sha:
                    raise ActionConflict(
                        "Action evidence changed while drafting; reload the source"
                    )
                existing = connection.execute(
                    "SELECT id FROM verity.actions WHERE proposal_key=%s", (key,)
                ).fetchone()
                if existing:
                    record = self._record(connection, self._row(connection, existing[0]))
                    if record.request.supersedes_action_id != request.supersedes_action_id:
                        raise ActionConflict("Existing action has different correction provenance")
                    return record
                self._check_supersedes(connection, request, source)
                payload, draft_errors = render_payload(request, source, draft_attempt)
                reasons = gate_reasons(request, source, adversarial, payload=payload)
                if draft_attempt.state != "drafted":
                    draft_errors.append("draft_not_completed")
                reasons += draft_errors
                risk = risk_for(request)
                action = Action(
                    run_id=run_id,
                    kind=request.kind,
                    payload=payload.model_dump(mode="json"),
                    risk_tier=risk,
                    evidence_claim_ids=request.evidence_claim_ids,
                    gate_result="blocked" if reasons else "allowed",
                    gate_reasons=reasons,
                    approval_state="pending" if risk == "high" else "not_required",
                )
                state = "blocked" if reasons else "awaiting_approval" if risk == "high" else "ready"
                now = datetime.now(UTC)
                payload_sha = digest(action.payload)
                event = ActionEvent(
                    sequence=0,
                    event="proposed",
                    actor="system",
                    reason="; ".join(reasons) if reasons else "Verification gate passed",
                    from_state=None,
                    to_state=state,
                    payload_sha256=payload_sha,
                    created_at=now,
                )
                connection.execute(
                    "INSERT INTO verity.actions VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (
                        action.id,
                        run_id,
                        key,
                        Jsonb(request.model_dump(mode="json")),
                        Jsonb(action.model_dump(mode="json")),
                        Jsonb(draft_attempt.model_dump(mode="json")),
                        Jsonb(adversarial.model_dump(mode="json")) if adversarial else None,
                        expected_source_sha,
                        payload_sha,
                        mode,
                        now,
                    ),
                )
                connection.execute(
                    "INSERT INTO verity.outbox VALUES (%s,%s,0,%s)", (action.id, state, now)
                )
                connection.execute(
                    "INSERT INTO verity.action_events VALUES (%s,0,%s)",
                    (action.id, Jsonb(event.model_dump(mode="json"))),
                )
                return self._record(connection, self._row(connection, action.id))
        except psycopg.Error:
            raise ActionError("Action and outbox could not be saved atomically") from None

    def transition(self, action_id, operation, *, expected_version, actor, reason):
        if operation not in ("approve", "reject", "simulate"):
            raise ActionError("Unknown outbox operation")
        if type(expected_version) is not int or expected_version < 0:
            raise ActionError("A nonnegative expected outbox version is required")
        if (
            not isinstance(actor, str)
            or not actor.strip()
            or len(actor) > 100
            or actor.casefold().strip() in ("system", "agent", "model")
        ):
            raise ActionError("An explicit operator identity is required")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
            raise ActionError("An operator reason is required")
        try:
            with self.state._connect() as connection:
                row = self._row(connection, action_id, lock=True)
                if row is None:
                    raise ActionError("Action was not found")
                record = self._record(connection, row)
                if operation == "simulate" and record.outbox.state == "simulated":
                    return record
                if record.outbox.version != expected_version:
                    raise ActionConflict("Outbox version changed; reload before deciding")
                required = "ready" if operation == "simulate" else "awaiting_approval"
                if record.outbox.state != required:
                    raise ActionConflict(
                        "This outbox state does not permit the requested operation"
                    )
                source = self._source(connection, record.action.run_id)
                payload = ActionPayload.model_validate(record.action.payload)
                expected_payload, errors = render_payload(
                    record.request, source, record.draft_attempt
                )
                if (
                    evidence_digest(source) != record.evidence_sha256
                    or gate_reasons(record.request, source, record.adversarial, payload=payload)
                    or errors
                    or digest(expected_payload.model_dump(mode="json")) != record.payload_sha256
                ):
                    raise ActionConflict(
                        "Current verification evidence no longer authorizes this action"
                    )
                approval = record.action.approval_state
                if operation == "approve":
                    approval, state = "approved", "ready"
                elif operation == "reject":
                    approval, state = "rejected", "rejected"
                else:
                    if record.action.risk_tier == "high" and approval != "approved":
                        raise ActionConflict("High-risk simulation requires explicit approval")
                    state = "simulated"
                action = Action.model_validate(
                    record.action.model_dump() | {"approval_state": approval}
                )
                now, version = datetime.now(UTC), record.outbox.version + 1
                event = ActionEvent(
                    sequence=version,
                    event=operation,
                    actor=actor.strip(),
                    reason=reason,
                    from_state=record.outbox.state,
                    to_state=state,
                    payload_sha256=record.payload_sha256,
                    created_at=now,
                )
                connection.execute(
                    "UPDATE verity.actions SET record=%s WHERE id=%s",
                    (Jsonb(action.model_dump(mode="json")), action_id),
                )
                connection.execute(
                    "UPDATE verity.outbox SET state=%s,version=%s,updated_at=%s WHERE action_id=%s",
                    (state, version, now, action_id),
                )
                connection.execute(
                    "INSERT INTO verity.action_events VALUES (%s,%s,%s)",
                    (action_id, version, Jsonb(event.model_dump(mode="json"))),
                )
                return self._record(connection, self._row(connection, action_id))
        except psycopg.Error:
            raise ActionError("Outbox transition could not be saved atomically") from None
