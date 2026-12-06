import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from app.__main__ import main
from app.actions.models import ActionRecord, ActionRequest
from app.actions.store import ActionConflict, ActionError, ActionStore
from app.config import Settings, get_settings
from app.ledger import Ledger
from app.sandbox.executor import SandboxedExecutor
from bench.check_actions import check, fixture_actions
from bench.check_verification import full_review

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def settings(request):
    if not request.config.getoption("--postgres"):
        pytest.skip("Use --postgres for action/outbox integration")
    settings = Settings()
    Ledger(settings.database_url).initialize()
    return settings


@pytest.fixture
def source(settings):
    analysis, review = asyncio.run(full_review(settings))
    supported = [verdict.claim_id for verdict in analysis.verdicts if verdict.status == "supported"]
    return analysis, review, supported


def request_for(source, *, kind="alert", target="regional_lead", claims=None, supersedes=None):
    return ActionRequest(
        kind=kind,
        target=target,
        evidence_claim_ids=claims or source[2],
        supersedes_action_id=supersedes,
    )


def propose(settings, source, request, **kwargs):
    async def run():
        async with fixture_actions(settings, **kwargs) as service:
            return await service.propose(source[0].run.id, request)

    return asyncio.run(run())


def test_contradiction_correction_and_high_risk_approval_acceptance(settings):
    report = asyncio.run(check(settings))
    assert report["passed"] and report["external_side_effects"] == 0
    assert report["blocked"]["outbox"]["state"] == "blocked"
    assert report["corrected_released"]["outbox"]["state"] == "ready"
    assert (
        report["corrected_released"]["request"]["supersedes_action_id"]
        == report["blocked"]["action"]["id"]
    )
    assert report["high_pending"]["action"]["approval_state"] == "pending"
    assert report["high_simulated"]["outbox"]["state"] == "simulated"
    assert [event["event"] for event in report["high_simulated"]["events"]] == [
        "proposed",
        "approve",
        "simulate",
    ]


def test_unsupported_evidence_never_reaches_the_drafting_model(settings, source):
    requests = []
    request = request_for(source, claims=[claim.id for claim in source[0].claims])
    record = propose(settings, source, request, requests=requests)
    assert record.outbox.state == "blocked" and record.draft_attempt.state == "skipped"
    assert requests == []
    assert "1,900,000" not in record.action.payload["body"]
    assert "caused by" not in record.action.payload["body"]
    with pytest.raises(ActionConflict):
        ActionStore(Ledger(settings.database_url)).transition(
            record.action.id,
            "approve",
            expected_version=0,
            actor="fixture-reviewer",
            reason="Must not approve unsupported facts",
        )


def test_high_risk_waits_and_simulation_has_no_executor_or_external_dispatch(
    settings, source, monkeypatch
):
    record = propose(settings, source, request_for(source, kind="ticket", target="finance_review"))
    store = ActionStore(Ledger(settings.database_url))
    assert record.action.gate_result == "allowed" and record.outbox.state == "awaiting_approval"
    forged = record.model_dump()
    forged["action"]["approval_state"] = "approved"
    forged["outbox"]["state"] = "ready"
    forged["events"][0]["to_state"] = "ready"
    with pytest.raises(ValidationError, match="explicit operator"):
        ActionRecord.model_validate(forged)
    with pytest.raises(ActionConflict):
        store.transition(
            record.action.id,
            "simulate",
            expected_version=0,
            actor="fixture-worker",
            reason="Pending probe",
        )
    approved = store.transition(
        record.action.id,
        "approve",
        expected_version=0,
        actor="fixture-reviewer",
        reason="Explicit fixture approval",
    )
    assert approved.outbox.state == "ready" and approved.outbox.version == 1
    assert approved.payload_sha256 == record.payload_sha256
    monkeypatch.setattr(
        SandboxedExecutor,
        "execute",
        lambda *args, **kwargs: pytest.fail("Simulation attempted to execute SQL"),
    )
    simulated = store.transition(
        record.action.id,
        "simulate",
        expected_version=1,
        actor="fixture-worker",
        reason="Local simulation",
    )
    assert simulated.outbox.state == "simulated" and len(simulated.events) == 3
    assert (
        store.transition(
            record.action.id,
            "simulate",
            expected_version=1,
            actor="fixture-worker",
            reason="Duplicate worker delivery",
        )
        == simulated
    )


def test_rejection_is_terminal_and_cannot_be_simulated(settings, source):
    record = propose(settings, source, request_for(source, target="external_review"))
    store = ActionStore(Ledger(settings.database_url))
    rejected = store.transition(
        record.action.id,
        "reject",
        expected_version=0,
        actor="fixture-reviewer",
        reason="Reject fixture",
    )
    assert rejected.outbox.state == "rejected" and rejected.action.approval_state == "rejected"
    with pytest.raises(ActionConflict):
        store.transition(
            record.action.id,
            "approve",
            expected_version=1,
            actor="fixture-reviewer",
            reason="Invalid reversal",
        )
    with pytest.raises(ActionConflict):
        store.transition(
            record.action.id,
            "simulate",
            expected_version=1,
            actor="fixture-worker",
            reason="Invalid simulation",
        )


def test_concurrent_approvals_allow_only_one_versioned_decision(settings, source):
    record = propose(settings, source, request_for(source, target="finance_review"))
    store = ActionStore(Ledger(settings.database_url))

    def approve(actor):
        try:
            store.transition(
                record.action.id,
                "approve",
                expected_version=0,
                actor=actor,
                reason="Concurrent fixture approval",
            )
            return True
        except ActionConflict:
            return False

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(approve, ("fixture-one", "fixture-two"))) == [False, True]
    saved = store.get(record.action.id)
    assert saved.outbox.version == 1 and len(saved.events) == 2


def test_duplicate_concurrent_proposals_create_one_action_and_outbox_entry(settings, source):
    async def run():
        async with fixture_actions(settings) as service:
            request = request_for(source)
            first, second = await asyncio.gather(
                service.propose(source[0].run.id, request),
                service.propose(source[0].run.id, request),
            )
            assert first == second
            assert len(service.store.list(run_id=source[0].run.id)) == 1
            return first

    record = asyncio.run(run())
    assert len(record.events) == 1 and record.outbox.version == 0


@pytest.mark.parametrize(
    "case",
    ["missing_adversary", "adversarial_concern", "unsafe_sql", "wrong_evidence", "risk_override"],
)
def test_fail_closed_action_paths_remain_blocked(settings, source, case):
    kwargs = {}
    request = request_for(source, target="external_review")
    if case == "missing_adversary":
        kwargs["with_adversary"] = False
    elif case == "adversarial_concern":
        kwargs["outcome"] = "concerns"
    elif case == "unsafe_sql":
        request = request_for(source, kind="scheduled_query", target="query_schedule")
        kwargs["mutate_draft"] = lambda draft: draft | {"followup_sql": "DELETE FROM orders"}
    elif case == "wrong_evidence":
        kwargs["mutate_draft"] = lambda draft: draft | {"evidence_claim_ids": [str(uuid4())]}
    else:
        kwargs["mutate_draft"] = lambda draft: (
            draft | {"risk_tier": "low", "approval_state": "approved"}
        )
    record = propose(settings, source, request, **kwargs)
    assert record.outbox.state == "blocked" and record.action.gate_result == "blocked"
    with pytest.raises(ActionConflict):
        ActionStore(Ledger(settings.database_url)).transition(
            record.action.id,
            "simulate",
            expected_version=0,
            actor="fixture-worker",
            reason="Blocked action probe",
        )


def test_payload_tampering_cannot_be_released(settings, source):
    record = propose(settings, source, request_for(source))
    state = Ledger(settings.database_url)
    altered = record.action.model_dump(mode="json")
    altered["payload"]["body"] = "Changed after gate evaluation"
    with state._connect() as connection:
        connection.execute(
            "UPDATE verity.actions SET record=%s WHERE id=%s", (Jsonb(altered), record.action.id)
        )
    try:
        with pytest.raises(ActionError, match="integrity"):
            ActionStore(state).transition(
                record.action.id,
                "simulate",
                expected_version=0,
                actor="fixture-worker",
                reason="Tamper probe",
            )
    finally:
        with state._connect() as connection:
            connection.execute(
                "UPDATE verity.actions SET record=%s WHERE id=%s",
                (Jsonb(record.action.model_dump(mode="json")), record.action.id),
            )
    assert ActionStore(state).get(record.action.id).outbox.version == 0


def test_source_change_during_drafting_rolls_back_all_outbox_writes(settings, source, monkeypatch):
    store = ActionStore(Ledger(settings.database_url))
    original = ActionStore.create

    def stale(self, run_id, request, draft_attempt, adversarial, expected_source_sha, **kwargs):
        return original(self, run_id, request, draft_attempt, adversarial, "0" * 64, **kwargs)

    monkeypatch.setattr(ActionStore, "create", stale)
    with pytest.raises(ActionConflict, match="changed"):
        propose(settings, source, request_for(source))
    assert store.list(run_id=source[0].run.id) == []


def test_foreign_evidence_and_mode_mismatch_cannot_release_actions(settings, source):
    record = propose(settings, source, request_for(source, claims=[uuid4()]))
    assert record.outbox.state == "blocked"

    async def run():
        async with fixture_actions(settings) as service:
            service.mode = "live"
            return await service.propose(source[0].run.id, request_for(source))

    with pytest.raises(ActionError, match="modes"):
        asyncio.run(run())


def test_a_correction_cannot_claim_a_foreign_retry_family(settings, source):
    blocked = propose(
        settings, source, request_for(source, claims=[claim.id for claim in source[0].claims])
    )
    other_analysis, other_review = asyncio.run(full_review(settings))
    other = (
        other_analysis,
        other_review,
        [verdict.claim_id for verdict in other_analysis.verdicts if verdict.status == "supported"],
    )
    with pytest.raises(ActionError, match="retry family"):
        propose(settings, other, request_for(other, supersedes=blocked.action.id))
    assert ActionStore(Ledger(settings.database_url)).list(run_id=other_analysis.run.id) == []


def test_operator_identity_and_reason_are_required_before_approval(settings, source):
    record = propose(settings, source, request_for(source, target="finance_review"))
    store = ActionStore(Ledger(settings.database_url))
    for actor, reason in (
        ("system", "Cannot impersonate a human"),
        ("", "Missing actor"),
        ("fixture-reviewer", ""),
    ):
        with pytest.raises(ActionError):
            store.transition(
                record.action.id, "approve", expected_version=0, actor=actor, reason=reason
            )
    assert store.get(record.action.id) == record


def test_new_state_tables_deny_analytics_access_even_with_read_write_transactions(settings):
    for table in ("actions", "outbox", "action_events"):
        for sql in (f"SELECT * FROM verity.{table}", f"DELETE FROM verity.{table} WHERE FALSE"):
            with psycopg.connect(settings.analytics_database_url.get_secret_value()) as connection:
                connection.execute("SET TRANSACTION READ WRITE")
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    connection.execute(sql)


def test_cli_drafting_inspection_and_explicit_approval(settings, source, capsys):
    get_settings.cache_clear()
    assert (
        main(
            [
                "draft-action",
                str(source[0].run.id),
                "--kind",
                "ticket",
                "--target",
                "finance_review",
                "--claim",
                str(source[2][0]),
                "--fixture",
            ]
        )
        == 0
    )
    pending = json.loads(capsys.readouterr().out)
    action_id = pending["action"]["id"]
    assert pending["outbox"]["state"] == "awaiting_approval"
    assert main(["show-action", action_id]) == 0
    assert json.loads(capsys.readouterr().out) == pending
    assert (
        main(
            [
                "simulate-action",
                action_id,
                "--version",
                "0",
                "--actor",
                "fixture-worker",
                "--reason",
                "Must wait",
            ]
        )
        == 1
    )
    assert json.loads(capsys.readouterr().out)["error"] == "ActionConflict"
    assert (
        main(
            [
                "approve-action",
                action_id,
                "--version",
                "0",
                "--actor",
                "fixture-reviewer",
                "--reason",
                "Explicit fixture approval",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["outbox"]["state"] == "ready"
    assert main(["list-actions", "--run", str(source[0].run.id)]) == 0
    assert len(json.loads(capsys.readouterr().out)) == 1
    get_settings.cache_clear()
