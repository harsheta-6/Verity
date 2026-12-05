import asyncio
import json
from hashlib import sha256
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.agents.extractor import bind_extraction
from app.async_tasks import complete_on_cancel
from app.claims.contracts import ClaimReview
from app.models import AnalysisResult, Claim, NarrativeDraft, QueryRecord, Run, Verdict
from app.retry.feedback import build_feedback
from app.retry.models import RetryAttempt, RetryResult, RetrySession, fully_supported
from app.retry.service import RetryWorkflow, RetryWorkflowError
from app.verify.models import ComparisonResult, Tier1Assessment
from app.verify.numeric import match_claim
from app.verify.routing_models import ClaimRoute
from bench.claim_cases import annotation, number


class MemoryHistory:
    def __init__(self):
        self.state = self
        self.session = None
        self.attempts = []

    def create(self, session):
        self.session = session.model_copy(deep=True)

    def add_attempt(self, session_id, index, run, feedback):
        self.attempts.append(
            RetryAttempt(
                index=index,
                analysis=AnalysisResult(run=run, provider_mode="fixture"),
                input_feedback=feedback,
            )
        )

    def get_review(self, run_id):
        return next(
            attempt.review for attempt in self.attempts if attempt.analysis.run.id == run_id
        )

    def get(self, session_id):
        if self.session is None:
            return None
        return RetryResult(session=self.session, attempts=self.attempts)

    def abort_active(self, session_id, error):
        for attempt in self.attempts:
            if attempt.analysis.run.status in ("pending", "running"):
                attempt.analysis.run = Run.model_validate(
                    attempt.analysis.run.model_dump() | {"status": "failed"}
                )
                attempt.analysis.error = error

    def finish(self, session_id, status, *, error=None):
        final = self.attempts[-1].analysis.run.id if self.attempts else None
        self.session = RetrySession.model_validate(
            self.session.model_dump()
            | {
                "status": status,
                "error": error,
                "final_run_id": final,
            }
        )
        self.get(session_id)


class Analyst:
    provider_mode = "fixture"

    def __init__(self, history, outcomes):
        self.history, self.outcomes = history, outcomes
        self.received = []

    async def analyze(self, question, dataset, *, run, feedback):
        self.received.append(feedback)
        outcome = self.outcomes[len(self.received) - 1]
        failed = outcome == "failed"
        value = 1 if outcome == "supported" else 0
        query = QueryRecord(
            run_id=run.id,
            role="primary",
            sql=f"SELECT {value} AS value",
            result_columns=["value"],
            result_rows=[[value]],
            row_count=1,
            runtime_ms=0,
        )
        analysis = AnalysisResult(
            run=Run.model_validate(
                run.model_dump() | {"status": "failed" if failed else "completed"}
            ),
            queries=[] if failed else [query],
            provider_mode="fixture",
            narrative=None if failed else NarrativeDraft(text="The value is 1."),
            error="RateLimitError: provider unavailable" if failed else None,
        )
        self.history.attempts[-1].analysis = analysis
        return analysis


class Reviewer:
    mode = "fixture"
    router = object()

    def __init__(self, history):
        self.history = history

    async def review(self, run_id):
        attempt = self.history.attempts[-1]
        analysis, query = attempt.analysis, attempt.analysis.queries[0]
        text = analysis.narrative.text
        claims = bind_extraction(
            text, annotation(text, [(text, "numeric", [number("1", [(0, 0)])])]), query
        )
        assessment = Tier1Assessment(
            primary_query_id=query.id,
            decision="pass",
            comparison=ComparisonResult(status="agreed", reason="Passing test control"),
        )
        verdict = match_claim(claims[0], query, "synthetic_ecommerce", assessment)
        analysis.claims, analysis.verdicts = claims, [verdict]
        analysis.verification_status = "routed_claims_checked"
        attempt.review = ClaimReview(
            run_id=run_id,
            primary_query_id=query.id,
            narrative_sha256=sha256(text.encode()).hexdigest(),
            extraction_mode="fixture",
            claims=claims,
            verdicts=[verdict],
            assessment=assessment,
            routes=[
                ClaimRoute(
                    claim_id=claims[0].id,
                    mechanical=verdict,
                    final=verdict,
                    statistical_state="not_needed",
                    reason="numeric_checks_settled",
                )
            ],
        )
        return analysis


def workflow(outcomes):
    history = MemoryHistory()
    analyst, reviewer = Analyst(history, outcomes), Reviewer(history)
    return RetryWorkflow(analyst, reviewer, history), history, analyst


@pytest.mark.parametrize(
    "outcomes,budget,status,count",
    [
        (["supported"], 2, "succeeded", 1),
        (["contradicted", "supported"], 2, "succeeded", 2),
        (["contradicted", "contradicted", "supported"], 2, "succeeded", 3),
        (["contradicted"] * 4, 2, "exhausted", 3),
        (["contradicted"] * 2, 0, "exhausted", 1),
        (["contradicted"] * 3, 1, "exhausted", 2),
        (["failed", "supported"], 2, "succeeded", 2),
    ],
)
def test_retries_stop_on_support_or_the_exact_budget(outcomes, budget, status, count):
    service, history, analyst = workflow(outcomes)
    result = asyncio.run(
        service.run("Report the value.", "synthetic_ecommerce", max_retries=budget)
    )
    assert (
        result.session.status == status and len(result.attempts) == len(analyst.received) == count
    )
    assert len({attempt.analysis.run.id for attempt in result.attempts}) == count
    assert analyst.received[0] is None
    for previous, current in zip(result.attempts, result.attempts[1:], strict=False):
        assert current.input_feedback == build_feedback(previous.analysis, previous.review)
        assert current.input_feedback.source_run_id == previous.analysis.run.id
    assert history.get(result.session.id) == result


def test_contradicted_original_remains_in_the_history_after_correction():
    service, _, _ = workflow(["contradicted", "supported"])
    result = asyncio.run(service.run("Report the value.", "synthetic_ecommerce"))
    first, second = result.attempts
    assert (
        first.analysis.queries[0].result_rows == [[0]]
        and first.analysis.verdicts[0].status == "contradicted"
    )
    assert (
        second.analysis.queries[0].result_rows == [[1]]
        and second.analysis.verdicts[0].status == "supported"
    )
    assert first.analysis.run.id != second.analysis.run.id


@pytest.mark.parametrize("budget", [-1, 3, True, "2"])
def test_invalid_retry_budgets_do_not_create_a_session(budget):
    service, history, _ = workflow(["supported"])
    with pytest.raises(ValidationError):
        asyncio.run(service.run("Report the value.", "synthetic_ecommerce", max_retries=budget))
    assert history.session is None


def test_review_failure_records_the_attempt_and_stops_without_leaking_error_text():
    service, history, analyst = workflow(["supported"])

    async def broken(run_id):
        raise RuntimeError("private diagnostic detail")

    service.reviewer.review = broken
    with pytest.raises(RetryWorkflowError, match="inspect its saved session"):
        asyncio.run(service.run("Report the value.", "synthetic_ecommerce"))
    result = history.get(history.session.id)
    assert result.session.status == "failed" and len(analyst.received) == 1
    assert "private diagnostic" not in result.model_dump_json()
    assert len(result.attempts[0].analysis.queries) == 1 and result.attempts[0].review is None


def test_cancelling_after_reservation_keeps_the_attempt_and_prevents_another():
    service, history, _ = workflow(["supported"])

    async def run():
        started = asyncio.Event()

        async def blocked(*args, **kwargs):
            started.set()
            await asyncio.Future()

        service.analyst.analyze = blocked
        task = asyncio.create_task(service.run("Report the value.", "synthetic_ecommerce"))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    result = history.get(history.session.id)
    assert result.session.status == "cancelled" and len(result.attempts) == 1
    assert result.attempts[0].analysis.run.status == "failed"


def test_durable_operations_settle_before_cancellation_propagates():
    async def run():
        started, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def write():
            started.set()
            await release.wait()
            finished.set()

        task = asyncio.create_task(complete_on_cancel(write()))
        await started.wait()
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert finished.is_set()

    asyncio.run(run())


def test_feedback_is_byte_bounded_and_marks_omitted_diagnostics():
    run = Run(question="Report the value.", dataset="synthetic_ecommerce", status="completed")
    claims = [Claim(run_id=run.id, text="界" * 2000, type="other") for _ in range(40)]
    verdicts = [
        Verdict(
            claim_id=claim.id, tier=1, status="unverifiable", confidence=0.0, reason="界" * 2000
        )
        for claim in claims
    ]
    query = QueryRecord(
        run_id=run.id,
        role="primary",
        sql="界" * 20000,
        result_columns=["v"],
        result_rows=[[1]],
        row_count=1,
        runtime_ms=0,
    )
    analysis = AnalysisResult(
        run=run, provider_mode="fixture", queries=[query], claims=claims, verdicts=verdicts
    )
    feedback = build_feedback(analysis, None)
    assert feedback.truncated and feedback.omitted_claims == 20
    assert len(feedback.previous_sql.encode("utf-8")) <= 20000
    assert len(json.dumps(feedback.model_dump(mode="json"), ensure_ascii=False).encode()) < 100000
    assert len(analysis.claims) == 40 and len(analysis.queries[0].sql) == 20000


def test_success_requires_routed_supported_claims_and_a_matching_review():
    service, _, _ = workflow(["supported"])
    result = asyncio.run(service.run("Report the value.", "synthetic_ecommerce"))
    attempt = result.attempts[0]
    assert fully_supported(attempt.analysis, attempt.review)
    assert not fully_supported(attempt.analysis, None)
    wrong = attempt.review.model_copy(update={"run_id": uuid4()})
    assert not fully_supported(attempt.analysis, wrong)
    attempt.analysis.verification_status = "not_run"
    assert not fully_supported(attempt.analysis, attempt.review)


def test_history_rejects_feedback_from_another_attempt():
    service, _, _ = workflow(["contradicted", "supported"])
    result = asyncio.run(service.run("Report the value.", "synthetic_ecommerce"))
    data = result.model_dump()
    data["attempts"][1]["input_feedback"]["source_run_id"] = uuid4()
    with pytest.raises(ValidationError, match="immediately preceding"):
        RetryResult.model_validate(data)
