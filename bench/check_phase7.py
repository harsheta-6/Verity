"""Simulated action-gate and approval acceptance on real PostgreSQL."""

import argparse
import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from app.actions.adversary import AdversarialVerifier
from app.actions.drafter import ActionDrafter
from app.actions.models import ActionRequest
from app.actions.service import ActionService
from app.actions.store import ActionConflict, ActionStore
from app.config import get_settings
from app.ledger import Ledger
from app.logging import configure_logging
from bench.check_phase6 import run_case
from bench.phase7_cases import action_provider


@asynccontextmanager
async def fixture_actions(
    settings,
    *,
    outcome="clear",
    requests=None,
    mutate_draft=None,
    mutate_audit=None,
    with_adversary=True,
):
    ledger = Ledger(settings.database_url)
    await asyncio.to_thread(ledger.initialize)
    async with (
        action_provider(settings, "drafter", requests=requests, mutate=mutate_draft) as provider,
        action_provider(
            settings, "adversary", outcome=outcome, requests=requests, mutate=mutate_audit
        ) as auditor,
    ):
        store = ActionStore(ledger)
        yield ActionService(
            store,
            ActionDrafter(provider),
            mode="fixture",
            adversary=AdversarialVerifier(auditor) if with_adversary else None,
        )


def request_for(attempt, *, kind="alert", target="regional_lead", supersedes=None):
    return ActionRequest(
        kind=kind,
        target=target,
        evidence_claim_ids=[claim.id for claim in attempt.analysis.claims],
        supersedes_action_id=supersedes,
    )


async def check(settings):
    history, _ = await run_case(settings, "retry_prose_demo")
    first, final = history.attempts
    requests = []
    async with fixture_actions(settings, requests=requests) as service:
        blocked = await service.propose(first.analysis.run.id, request_for(first))
        if blocked.outbox.state != "blocked" or not any(
            reason.startswith("claim_contradicted:") for reason in blocked.action.gate_reasons
        ):
            raise AssertionError("Contradicted evidence did not block the action")
        if requests:
            raise AssertionError("Unsupported evidence reached the drafting model")
        released = await service.propose(
            final.analysis.run.id, request_for(final, supersedes=blocked.action.id)
        )
        if released.outbox.state != "ready" or released.action.risk_tier != "medium":
            raise AssertionError("Corrected evidence did not release the new action")
        if await service.propose(final.analysis.run.id, released.request) != released:
            raise AssertionError("Repeated proposals were not idempotent")
        low = await service.propose(
            final.analysis.run.id, request_for(final, kind="internal_note", target="local_notes")
        )
        high = await service.propose(
            final.analysis.run.id, request_for(final, kind="ticket", target="finance_review")
        )
        if high.outbox.state != "awaiting_approval" or high.action.approval_state != "pending":
            raise AssertionError("High-risk action did not wait for approval")
        try:
            service.store.transition(
                high.action.id,
                "simulate",
                expected_version=0,
                actor="fixture-worker",
                reason="Blocked simulation probe",
            )
        except ActionConflict:
            pass
        else:
            raise AssertionError("High-risk simulation bypassed human approval")
        approved = service.store.transition(
            high.action.id,
            "approve",
            expected_version=0,
            actor="fixture-reviewer",
            reason="Approval state-machine acceptance fixture",
        )
        simulated = service.store.transition(
            high.action.id,
            "simulate",
            expected_version=1,
            actor="fixture-worker",
            reason="Local simulation only",
        )
        if (
            service.store.transition(
                high.action.id,
                "simulate",
                expected_version=1,
                actor="fixture-worker",
                reason="Idempotent worker retry",
            )
            != simulated
        ):
            raise AssertionError("Simulation was not idempotent")
        rejectable = await service.propose(
            final.analysis.run.id, request_for(final, target="external_review")
        )
        rejected = service.store.transition(
            rejectable.action.id,
            "reject",
            expected_version=0,
            actor="fixture-reviewer",
            reason="Rejection state-machine acceptance fixture",
        )
        scheduled = await service.propose(
            final.analysis.run.id,
            request_for(final, kind="scheduled_query", target="query_schedule"),
        )
        if (
            scheduled.action.gate_result != "allowed"
            or not scheduled.action.payload["followup_sql"]
        ):
            raise AssertionError("Read-only scheduled draft was not retained")
        for record in (blocked, released, low, simulated, rejected, scheduled):
            loaded = service.store.get(record.action.id)
            expected = simulated if record.action.id == high.action.id else record
            if loaded != expected:
                raise AssertionError("Outbox history did not round-trip")
    async with fixture_actions(settings, outcome="concerns") as service:
        opposed = await service.propose(
            final.analysis.run.id, request_for(final, kind="ticket", target="external_review")
        )
        if opposed.outbox.state != "blocked" or opposed.adversarial.outcome != "concerns":
            raise AssertionError("Adversarial concern did not block release")
    return {
        "phase": 7,
        "passed": True,
        "checked_at": datetime.now(UTC).isoformat(),
        "model_mode": "scripted_http_fixture",
        "database": "real_postgresql",
        "simulation_only": True,
        "external_side_effects": 0,
        "live_model_validation": "deferred_by_user",
        "adversarial_accuracy_measured": False,
        "retry_session_id": str(history.session.id),
        "blocked": blocked.model_dump(mode="json"),
        "corrected_released": released.model_dump(mode="json"),
        "low_risk": low.model_dump(mode="json"),
        "high_pending": high.model_dump(mode="json"),
        "high_approved": approved.model_dump(mode="json"),
        "high_simulated": simulated.model_dump(mode="json"),
        "rejected": rejected.model_dump(mode="json"),
        "scheduled_draft": scheduled.model_dump(mode="json"),
        "adversarial_blocked": opposed.model_dump(mode="json"),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("docs/phase7-validation.json"))
    args = parser.parse_args(argv)
    configure_logging("WARNING")
    report = asyncio.run(check(get_settings()))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "passed": report["passed"],
                "simulation_only": True,
                "states": {
                    key: report[key]["outbox"]["state"]
                    for key in (
                        "blocked",
                        "corrected_released",
                        "low_risk",
                        "high_pending",
                        "high_approved",
                        "high_simulated",
                        "rejected",
                        "scheduled_draft",
                        "adversarial_blocked",
                    )
                },
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
