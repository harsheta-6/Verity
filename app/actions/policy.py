import hashlib
import json

from app.actions.models import ActionFact, ActionPayload
from app.claims.text import CAUSAL
from app.datasets import get_dataset
from app.sandbox.guard import SqlRejected, validate_sql

TARGETS = {
    "local_notes": ("internal", False),
    "regional_lead": ("internal", False),
    "ticket_queue": ("internal", False),
    "query_schedule": ("internal", False),
    "external_review": ("external", False),
    "finance_review": ("internal", True),
}
TEMPLATES = {
    "internal_note": {"record"},
    "alert": {"request_review", "investigate"},
    "ticket": {"request_review", "investigate"},
    "scheduled_query": {"follow_up"},
}
DEFAULT_TEMPLATE = {
    "internal_note": "record",
    "alert": "request_review",
    "ticket": "investigate",
    "scheduled_query": "follow_up",
}
ADVERSARIAL_MIN_CONFIDENCE = 0.8
TITLES = {
    "record": "Record findings",
    "request_review": "Review findings",
    "investigate": "Investigate findings",
    "follow_up": "Follow up on findings",
}


def digest(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def evidence_digest(source):
    return digest(source.model_dump(mode="json"))


def proposal_key(run_id, request, source_sha256):
    data = request.model_dump(mode="json", exclude={"supersedes_action_id"})
    data["evidence_claim_ids"] = sorted(data["evidence_claim_ids"])
    # Persisted proposal keys depend on this namespace.
    return digest(
        {"policy": "phase7-v1", "run_id": str(run_id), "request": data, "source": source_sha256}
    )


def risk_for(request):
    audience, money = TARGETS[request.target]
    return (
        "high"
        if audience == "external" or money
        else "low"
        if request.kind == "internal_note"
        else "medium"
    )


def gate_reasons(request, source, adversarial=None, *, payload=None, require_adversarial=True):
    reasons = []
    analysis, review = source.analysis, source.review
    if analysis.run.status != "completed" or analysis.verification_status not in (
        "mechanical_claims_checked",
        "routed_claims_checked",
    ):
        reasons.append("analysis_not_verified")
    if review is None or review.status != "complete":
        reasons.append("review_incomplete")
    claims = {claim.id: claim for claim in analysis.claims}
    verdicts = {verdict.claim_id: verdict for verdict in analysis.verdicts}
    queries = {query.id: query for query in analysis.queries}
    for claim_id in request.evidence_claim_ids:
        claim, verdict = claims.get(claim_id), verdicts.get(claim_id)
        if claim is None or verdict is None or claim.run_id != analysis.run.id:
            reasons.append(f"missing_or_foreign_claim:{claim_id}")
        elif verdict.status != "supported":
            reasons.append(f"claim_{verdict.status}:{claim_id}")
        elif claim.type == "causal" or CAUSAL.search(claim.text):
            reasons.append(f"causal_claim:{claim_id}")
        else:
            linked = queries.get(claim.linked_query)
            if linked is None or linked.error or linked.truncated or not linked.result_rows:
                reasons.append(f"claim_evidence_unavailable:{claim_id}")
            for reference in verdict.evidence_refs:
                query = queries.get(reference.query_id)
                if (
                    query is None
                    or query.error
                    or query.truncated
                    or (
                        reference.cell is not None
                        and (
                            reference.cell.row_index >= len(query.result_rows)
                            or reference.cell.column_index >= len(query.result_columns)
                        )
                    )
                ):
                    reasons.append(f"claim_citation_invalid:{claim_id}")
                    break
    if source.retry_session is not None and (
        source.retry_session.status != "succeeded"
        or source.retry_session.final_run_id != analysis.run.id
    ):
        reasons.append("retry_attempt_not_final_success")
    if risk_for(request) in ("medium", "high"):
        if (
            review is None
            or review.assessment is None
            or review.assessment.decision != "pass"
            or review.assessment.comparison.status != "agreed"
            or review.rederived is None
            or review.rederived.error
            or review.rederived.truncated
        ):
            reasons.append("independent_rederivation_not_agreed")
    if risk_for(request) == "high" and require_adversarial:
        if (
            adversarial is None
            or adversarial.outcome != "clear"
            or adversarial.issues
            or not adversarial.evidence_refs
            or adversarial.confidence
            < max(ADVERSARIAL_MIN_CONFIDENCE, adversarial.minimum_confidence)
        ):
            reasons.append("adversarial_clearance_missing")
        elif (
            set(adversarial.checked_claim_ids) != set(request.evidence_claim_ids)
            or adversarial.evidence_sha256 != evidence_digest(source)
            or payload is None
            or adversarial.payload_sha256 != digest(payload.model_dump(mode="json"))
        ):
            reasons.append("adversarial_evidence_mismatch")
        elif len(adversarial.checked_claim_ids) != len(set(adversarial.checked_claim_ids)):
            reasons.append("adversarial_claim_coverage_invalid")
        else:
            allowed = (
                {
                    review.primary_query_id: next(
                        (
                            query
                            for query in analysis.queries
                            if query.id == review.primary_query_id
                        ),
                        None,
                    )
                }
                if review
                else {}
            )
            if review and review.rederived:
                allowed[review.rederived.id] = review.rederived
            for ref in adversarial.evidence_refs:
                query = allowed.get(ref.query_id)
                if (
                    query is None
                    or query.error
                    or query.truncated
                    or (
                        ref.cell is not None
                        and (
                            ref.cell.row_index >= len(query.result_rows)
                            or ref.cell.column_index >= len(query.result_columns)
                        )
                    )
                ):
                    reasons.append("adversarial_citation_invalid")
                    break
    return reasons


def render_payload(request, source, draft_attempt):
    template = (
        draft_attempt.draft.template if draft_attempt.draft else DEFAULT_TEMPLATE[request.kind]
    )
    errors = []
    if template not in TEMPLATES[request.kind]:
        errors.append("draft_template_mismatch")
        template = DEFAULT_TEMPLATE[request.kind]
    if draft_attempt.draft and (
        set(draft_attempt.draft.evidence_claim_ids) != set(request.evidence_claim_ids)
        or len(draft_attempt.draft.evidence_claim_ids) != len(request.evidence_claim_ids)
    ):
        errors.append("draft_evidence_mismatch")
    if draft_attempt.state == "failed":
        errors.append(draft_attempt.error or "draft_failed")
    sql = draft_attempt.draft.followup_sql if draft_attempt.draft else None
    if request.kind == "scheduled_query":
        if sql is None:
            errors.append("followup_sql_missing")
        else:
            try:
                sql = validate_sql(sql, get_dataset(source.analysis.run.dataset))
            except SqlRejected:
                errors.append("unsafe_followup_sql")
                sql = None
    elif sql is not None:
        errors.append("unexpected_followup_sql")
        sql = None
    verdicts = {verdict.claim_id: verdict for verdict in source.analysis.verdicts}
    facts = [
        ActionFact(claim_id=claim.id, text=claim.text)
        for claim in source.analysis.claims
        if claim.id in request.evidence_claim_ids
        and verdicts.get(claim.id)
        and verdicts[claim.id].status == "supported"
        and claim.type != "causal"
        and not CAUSAL.search(claim.text)
    ]
    audience, money = TARGETS[request.target]
    body = (
        "Review the following findings:\n" + "\n".join(f"- {fact.text}" for fact in facts)
        if facts
        else "Evidence requires review before this action can proceed."
    )
    return ActionPayload(
        title=TITLES[template],
        body=body,
        target=request.target,
        audience=audience,
        financial_impact=money,
        template=template,
        facts=facts,
        followup_sql=sql,
        cadence=request.cadence,
    ), errors
