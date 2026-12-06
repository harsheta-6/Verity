import asyncio
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest

from app.__main__ import main
from app.config import Settings, get_settings
from app.ledger import Ledger, LedgerError
from app.models import Run
from app.retry.feedback import build_feedback
from app.retry.ledger import RetryLedger
from app.retry.models import RetrySession
from app.retry.service import RetryWorkflowError
from bench.check_retries import fixture_workflow, run_case

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def settings(request):
    if not request.config.getoption("--postgres"):
        pytest.skip("Use --postgres for retry-session integration")
    settings = Settings()
    Ledger(settings.database_url).initialize()
    return settings


def test_seeded_filter_error_is_caught_then_corrected_with_exact_saved_feedback(settings):
    result, requests = asyncio.run(run_case(settings))
    first, final = result.attempts
    assert result.session.status == "succeeded"
    assert first.review.assessment.comparison.status == "disagreed"
    assert all(verdict.status == "unverifiable" for verdict in first.analysis.verdicts)
    assert {finding.code for finding in final.input_feedback.findings} >= {
        "question_status_filter",
        "rederivation_mismatch",
    }
    assert final.analysis.queries[0].result_rows == [["2025-05", "2400000"], ["2025-06", "1800000"]]
    assert all(verdict.status == "supported" for verdict in final.analysis.verdicts)
    assert first.analysis.run.id != final.analysis.run.id
    assert all(len(attempt.analysis.queries) == 2 for attempt in result.attempts)
    analyst = [
        item["context"]
        for item in requests
        if item["role"] == "analyst" and item["output"] == "SqlDraft"
    ]
    assert "verifier_feedback" not in analyst[0]
    assert analyst[1]["verifier_feedback"] == final.input_feedback.model_dump(mode="json")
    assert all(
        set(item["context"]) == {"question", "schema"}
        for item in requests
        if item["role"] == "rederiver"
    )
    assert Ledger(settings.database_url).get(first.analysis.run.id) == first.analysis


@pytest.mark.parametrize(
    "name,status,count",
    [
        ("retry_prose_demo", "succeeded", 2),
        ("retry_exhausted_demo", "exhausted", 3),
        ("retry_last_attempt_demo", "succeeded", 3),
    ],
)
def test_prose_corrections_and_retry_cap_are_persisted(settings, name, status, count):
    result, requests = asyncio.run(run_case(settings, name))
    assert result.session.status == status and len(result.attempts) == count
    if name == "retry_prose_demo":
        assert result.attempts[0].analysis.verdicts[1].status == "contradicted"
        assert result.attempts[1].input_feedback.claims[0].status == "contradicted"
    assert (
        sum(item["role"] == "analyst" and item["output"] == "SqlDraft" for item in requests)
        == count
    )


def test_reservations_reject_duplicate_positions_and_wrong_feedback_without_orphan_runs(settings):
    state = Ledger(settings.database_url)
    history = RetryLedger(state)
    session = RetrySession(
        question="A controlled failure.", dataset="synthetic_ecommerce", provider_mode="fixture"
    )
    history.create(session)
    first = Run(question=session.question, dataset=session.dataset)
    history.add_attempt(session.id, 0, first, None)
    duplicate = Run(question=session.question, dataset=session.dataset)
    with pytest.raises(LedgerError, match="position"):
        history.add_attempt(session.id, 0, duplicate, None)
    assert state.get(duplicate.id) is None
    with pytest.raises(LedgerError, match="not finished"):
        history.add_attempt(session.id, 1, duplicate, None)
    state.start(first.id)
    state.finish(first.id, error="controlled_fixture_failure")
    feedback = build_feedback(state.get(first.id), None)
    wrong = feedback.model_copy(update={"source_run_id": uuid4()})
    with pytest.raises(LedgerError, match="preceding"):
        history.add_attempt(session.id, 1, duplicate, wrong)
    assert state.get(duplicate.id) is None
    history.add_attempt(session.id, 1, duplicate, feedback)
    assert history.get(session.id).attempts[1].input_feedback == feedback
    history.abort_active(session.id, "fixture_cleanup")
    history.finish(session.id, "cancelled", error="fixture_cleanup")
    with pytest.raises(LedgerError, match="active"):
        history.add_attempt(
            session.id, 2, Run(question=session.question, dataset=session.dataset), feedback
        )


def test_concurrent_duplicate_reservations_allow_only_one_attempt(settings):
    state = Ledger(settings.database_url)
    history = RetryLedger(state)
    session = RetrySession(
        question="Reservation race.", dataset="synthetic_ecommerce", provider_mode="fixture"
    )
    history.create(session)
    runs = [Run(question=session.question, dataset=session.dataset) for _ in range(2)]

    def reserve(run):
        try:
            history.add_attempt(session.id, 0, run, None)
            return True
        except LedgerError:
            return False

    with ThreadPoolExecutor(max_workers=2) as executor:
        assert sorted(executor.map(reserve, runs)) == [False, True]
    assert sum(state.get(run.id) is not None for run in runs) == 1
    assert len(history.get(session.id).attempts) == 1
    history.abort_active(session.id, "fixture_cleanup")
    history.finish(session.id, "cancelled", error="fixture_cleanup")


def test_review_failure_keeps_recorded_rederivation_and_closes_the_attempt(settings):
    captured = {}

    async def run():
        async with fixture_workflow(settings) as (workflow, fixture):

            async def broken(narrative, query):
                captured["run_id"] = query.run_id
                raise RuntimeError("private extraction diagnostic")

            workflow.reviewer.extractor.extract = broken
            with pytest.raises(RetryWorkflowError):
                await workflow.run(fixture.case.question, fixture.case.dataset)
            return workflow

    workflow = asyncio.run(run())
    with workflow.history.state._connect() as connection:
        session_id = connection.execute(
            "SELECT session_id FROM verity.retry_attempts WHERE run_id=%s", (captured["run_id"],)
        ).fetchone()[0]
    result = workflow.history.get(session_id)
    assert result.session.status == "failed" and len(result.attempts) == 1
    attempt = result.attempts[0]
    assert len(attempt.analysis.queries) == 2 and attempt.review is None
    assert "private extraction" not in result.model_dump_json()
    derived = next(query for query in attempt.analysis.queries if query.role == "rederived")
    with pytest.raises(LedgerError, match="Closed retry"):
        workflow.history.state.save_verification_query(derived.model_copy(update={"id": uuid4()}))


def test_cancelling_an_inflight_verifier_keeps_its_query_before_closing_session(settings):
    captured = {}

    async def run():
        async with fixture_workflow(settings) as (workflow, fixture):
            recording = workflow.reviewer.verifier.rederiver.executor
            original = recording.executor.execute
            started, release = threading.Event(), threading.Event()

            def blocked(sql, dataset, run_id, *, role="primary"):
                if role == "rederived":
                    captured["run_id"] = run_id
                    started.set()
                    assert release.wait(timeout=5)
                return original(sql, dataset, run_id, role=role)

            recording.executor.execute = blocked
            task = asyncio.create_task(workflow.run(fixture.case.question, fixture.case.dataset))
            assert await asyncio.to_thread(started.wait, 5)
            task.cancel()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            return workflow

    workflow = asyncio.run(run())
    with workflow.history.state._connect() as connection:
        session_id = connection.execute(
            "SELECT session_id FROM verity.retry_attempts WHERE run_id=%s", (captured["run_id"],)
        ).fetchone()[0]
    result = workflow.history.get(session_id)
    assert result.session.status == "cancelled" and len(result.attempts) == 1
    assert [query.role for query in result.attempts[0].analysis.queries] == ["primary", "rederived"]
    assert result.attempts[0].review is None


def test_retry_tables_are_private_to_state_writer(settings):
    for table in ("retry_sessions", "retry_attempts"):
        with psycopg.connect(settings.analytics_database_url.get_secret_value()) as connection:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute(f"SELECT * FROM verity.{table}")


def test_a_session_cannot_claim_success_for_an_unreviewed_attempt(settings):
    state = Ledger(settings.database_url)
    history = RetryLedger(state)
    session = RetrySession(
        question="Unreviewed attempt.", dataset="synthetic_ecommerce", provider_mode="fixture"
    )
    history.create(session)
    run = Run(question=session.question, dataset=session.dataset)
    history.add_attempt(session.id, 0, run, None)
    state.start(run.id)
    state.finish(run.id, error="controlled_fixture_failure")
    with pytest.raises(ValueError, match="fully supported"):
        history.finish(session.id, "succeeded")
    assert history.get(session.id).session.status == "running"
    history.finish(session.id, "failed", error="controlled_fixture_failure")


def test_cli_retry_and_session_reload_are_identical_and_exhaustion_is_nonzero(settings, capsys):
    get_settings.cache_clear()
    assert main(["analyze", "--fixture-case", "retry_west_demo", "--retry"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert main(["show-session", result["session"]["id"]]) == 0
    assert json.loads(capsys.readouterr().out) == result
    assert main(["show-run", result["attempts"][0]["analysis"]["run"]["id"]]) == 0
    assert json.loads(capsys.readouterr().out) == result["attempts"][0]["analysis"]
    assert (
        main(["analyze", "--fixture-case", "retry_exhausted_demo", "--retry", "--max-retries", "0"])
        == 1
    )
    assert json.loads(capsys.readouterr().out)["session"]["status"] == "exhausted"
    get_settings.cache_clear()
