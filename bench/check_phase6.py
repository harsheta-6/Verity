"""Bounded retry acceptance using scripted providers and real PostgreSQL."""

import argparse
import asyncio
import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from app.agents.analyst import Analyst
from app.agents.extractor import ClaimExtractor
from app.agents.judge import LLMJudge
from app.agents.rederive import Rederiver
from app.claims.service import ClaimReviewer
from app.config import get_settings
from app.ledger import Ledger
from app.logging import configure_logging
from app.retry.evidence import RecordingExecutor
from app.retry.feedback import build_feedback
from app.retry.ledger import RetryLedger
from app.retry.service import RetryWorkflow
from app.sandbox.executor import SandboxedExecutor
from app.schema import SchemaInspector
from app.verify.router import StatisticsRunner, TierRouter
from app.verify.tier1 import Tier1Verifier
from bench.phase5_cases import judge_provider
from bench.phase6_cases import RetryFixtures


@asynccontextmanager
async def fixture_workflow(settings, name="retry_west_demo"):
    ledger = Ledger(settings.database_url)
    await asyncio.to_thread(ledger.initialize)
    executor = SandboxedExecutor(settings.analytics_database_url)
    recording = RecordingExecutor(executor, ledger)
    inspector = SchemaInspector(settings.analytics_database_url)
    fixture = RetryFixtures(settings, name)
    async with (
        fixture.provider("analyst") as analyst_provider,
        fixture.provider("extractor") as extractor_provider,
        fixture.provider("rederiver") as rederive_provider,
        judge_provider(settings) as independent,
    ):
        analyst = Analyst(analyst_provider, inspector, executor, ledger, provider_mode="fixture")
        reviewer = ClaimReviewer(
            ClaimExtractor(extractor_provider),
            Tier1Verifier(Rederiver(rederive_provider, recording)),
            inspector,
            ledger,
            mode="fixture",
            router=TierRouter(
                LLMJudge(independent, analyst_model=analyst_provider.model_name),
                StatisticsRunner(recording),
            ),
        )
        yield RetryWorkflow(analyst, reviewer, RetryLedger(ledger)), fixture


async def run_case(settings, name="retry_west_demo", *, max_retries=2):
    async with fixture_workflow(settings, name) as (workflow, fixture):
        result = await workflow.run(
            fixture.case.question, fixture.case.dataset, max_retries=max_retries
        )
        if workflow.history.get(result.session.id) != result:
            raise AssertionError("Retry session did not round-trip")
        for previous, current in zip(result.attempts, result.attempts[1:], strict=False):
            if current.input_feedback != build_feedback(previous.analysis, previous.review):
                raise AssertionError("Retry input did not match the saved verifier feedback")
        return result, fixture.requests


async def check(settings):
    scenarios = (
        ("retry_west_demo", 2, "succeeded", 2),
        ("retry_prose_demo", 2, "succeeded", 2),
        ("retry_last_attempt_demo", 2, "succeeded", 3),
        ("retry_clean_demo", 2, "succeeded", 1),
        ("retry_query_error_demo", 2, "succeeded", 2),
        ("retry_causal_demo", 2, "succeeded", 2),
        ("retry_exhausted_demo", 2, "exhausted", 3),
        ("retry_exhausted_demo", 0, "exhausted", 1),
    )
    cases = []
    for name, budget, status, count in scenarios:
        result, requests = await run_case(settings, name, max_retries=budget)
        if result.session.status != status or len(result.attempts) != count:
            raise AssertionError(f"Unexpected bounded retry outcome: {name}/{budget}")
        if status == "succeeded":
            final = result.attempts[-1].analysis
            primary = next(query for query in final.queries if query.role == "primary")
            if primary.result_rows != [["2025-05", "2400000"], ["2025-06", "1800000"]]:
                raise AssertionError("Corrected result failed independent Phase 1 ground truth")
        cases.append(
            {
                "case": name,
                "max_retries": budget,
                "passed": True,
                "attempt_count": count,
                "status": status,
                "persisted_and_reloaded": True,
                "analyst_feedback_requests": sum(
                    "verifier_feedback" in item["context"]
                    for item in requests
                    if item["role"] == "analyst" and item["output"] == "SqlDraft"
                ),
                "rederiver_context_isolated": all(
                    set(item["context"]) == {"question", "schema"}
                    for item in requests
                    if item["role"] == "rederiver"
                ),
                "history": result.model_dump(mode="json"),
            }
        )
    return {
        "phase": 6,
        "passed": True,
        "checked_at": datetime.now(UTC).isoformat(),
        "model_mode": "scripted_http_fixture",
        "database": "real_postgresql",
        "live_model_validation": "deferred_by_user",
        "model_correction_accuracy_measured": False,
        "maximum_total_attempts": 3,
        "scenarios": cases,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("docs/phase6-validation.json"))
    args = parser.parse_args(argv)
    configure_logging("WARNING")
    report = asyncio.run(check(get_settings()))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "passed": True,
                "model_mode": report["model_mode"],
                "scenarios": [
                    {key: case[key] for key in ("case", "max_retries", "status", "attempt_count")}
                    for case in report["scenarios"]
                ],
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
