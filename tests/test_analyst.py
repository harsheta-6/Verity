"""Workflow failures retain audit history and never turn into completed drafts."""

import asyncio
import json
import threading

import pytest
from pydantic import SecretStr

from app.agents.analyst import Analyst
from app.models import AnalysisResult, NarrativeDraft, QueryRecord, Run, SqlDraft
from app.providers import RateLimitError
from app.sandbox.executor import SandboxedExecutor
from app.schema import SchemaDescription, SchemaError


class MemoryLedger:
    def __init__(self):
        self.run = None
        self.queries = []
        self.narrative = None
        self.error = None
        self.mode = None

    def create(self, run, *, provider_mode):
        self.run = run
        self.mode = provider_mode

    def start(self, run_id):
        self.run = Run.model_validate(self.run.model_dump() | {"status": "running"})

    def save_query(self, query):
        self.queries.append(query)

    def finish(self, run_id, *, narrative=None, error=None):
        self.narrative, self.error = narrative, error
        self.run = Run.model_validate(
            self.run.model_dump() | {"status": "failed" if error is not None else "completed"}
        )

    def get(self, run_id):
        return AnalysisResult(
            run=self.run,
            queries=self.queries,
            narrative=self.narrative,
            error=self.error,
            provider_mode=self.mode,
        )


class Inspector:
    def inspect(self, dataset):
        return SchemaDescription(
            dataset=dataset.id,
            schema_name=dataset.schema,
            definitions=dataset.description,
            tables=[],
        )


class Executor:
    def __init__(self, *, many=False):
        self.many = many

    def execute(self, sql, dataset, run_id):
        return QueryRecord(
            run_id=run_id,
            role="primary",
            sql=sql,
            executed_sql=sql,
            result_columns=["value"],
            result_rows=[[1]] * (1000 if self.many else 1),
            row_count=1001 if self.many else 1,
            runtime_ms=1,
            truncated=self.many,
        )


class Provider:
    def __init__(self, *, fail_at=None, sql="SELECT 1 AS value", cancel=False):
        self.fail_at, self.sql, self.cancel = fail_at, sql, cancel
        self.requests = []

    async def structured(self, prompt, output_model, *, system_prompt=None):
        self.requests.append(json.loads(prompt))
        if output_model is self.fail_at:
            if self.cancel:
                raise asyncio.CancelledError()
            raise RateLimitError(attempts=3)
        if output_model is SqlDraft:
            return SqlDraft(sql=self.sql)
        return NarrativeDraft(text="The shown value is 1.", caveats=["Unverified draft."])


def analyze(provider, *, inspector=None, executor=None):
    ledger = MemoryLedger()
    agent = Analyst(
        provider, inspector or Inspector(), executor or Executor(), ledger, provider_mode="fixture"
    )
    return agent, ledger


def test_success_returns_the_saved_unverified_draft():
    provider = Provider()
    agent, ledger = analyze(provider)
    result = asyncio.run(agent.analyze("What is the value?", "synthetic_ecommerce"))
    assert result.run.status == "completed"
    assert result.verification_status == "not_run"
    assert result.provider_mode == "fixture"
    assert result.queries[0].run_id == result.run.id
    assert provider.requests[0]["schema"]["dataset"] == "synthetic_ecommerce"
    assert provider.requests[1]["query"]["result_rows"] == [[1]]
    assert ledger.get(result.run.id) == result


@pytest.mark.parametrize("fail_at", [SqlDraft, NarrativeDraft])
def test_provider_failures_save_failed_runs_and_any_existing_query(fail_at):
    agent, ledger = analyze(Provider(fail_at=fail_at))
    result = asyncio.run(agent.analyze("What is the value?", "synthetic_ecommerce"))
    assert result.run.status == "failed"
    assert result.narrative is None
    assert "RateLimitError" in result.error
    assert len(result.queries) == (1 if fail_at is NarrativeDraft else 0)


def test_unsafe_sql_skips_narrative_and_is_saved_as_a_failed_attempt(monkeypatch):
    monkeypatch.setattr(
        "app.sandbox.executor.psycopg.connect",
        lambda *a, **kw: pytest.fail("Unexpected database call"),
    )
    provider = Provider(sql="DROP TABLE orders")
    agent, _ = analyze(provider, executor=SandboxedExecutor(SecretStr("unused")))
    result = asyncio.run(agent.analyze("A malicious fixture", "synthetic_ecommerce"))
    assert result.run.status == "failed"
    assert result.queries[0].error.startswith("sql_rejected:")
    assert len(provider.requests) == 1
    assert result.narrative is None


def test_cancellation_is_persisted_then_propagated():
    agent, ledger = analyze(Provider(fail_at=NarrativeDraft, cancel=True))
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(agent.analyze("What is the value?", "synthetic_ecommerce"))
    assert ledger.run.status == "failed"
    assert ledger.error == "analysis_cancelled"
    assert len(ledger.queries) == 1


def test_cancelling_an_inflight_query_keeps_its_record_before_finishing():
    class BlockingExecutor(Executor):
        def __init__(self):
            super().__init__()
            self.started = threading.Event()
            self.release = threading.Event()

        def execute(self, *args):
            self.started.set()
            assert self.release.wait(timeout=2)
            return super().execute(*args)

    executor = BlockingExecutor()
    agent, ledger = analyze(Provider(), executor=executor)

    async def run():
        task = asyncio.create_task(agent.analyze("What is the value?", "synthetic_ecommerce"))
        assert await asyncio.to_thread(executor.started.wait, 2)
        task.cancel()
        executor.release.set()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert ledger.run.status == "failed"
    assert ledger.error == "analysis_cancelled"
    assert len(ledger.queries) == 1


def test_schema_failure_stops_before_any_provider_call():
    class BrokenInspector:
        def inspect(self, dataset):
            raise SchemaError("Dataset tables are missing or inaccessible")

    provider = Provider()
    agent, _ = analyze(provider, inspector=BrokenInspector())
    result = asyncio.run(agent.analyze("What is the value?", "synthetic_ecommerce"))
    assert result.run.status == "failed"
    assert provider.requests == []
    assert result.queries == []


def test_narrative_preview_is_bounded_without_changing_the_saved_result():
    provider = Provider()
    agent, _ = analyze(provider, executor=Executor(many=True))
    result = asyncio.run(agent.analyze("Show values.", "synthetic_ecommerce"))
    query_context = provider.requests[-1]["query"]
    assert len(query_context["result_rows"]) == 50
    assert query_context["narrative_preview"] is True
    assert query_context["truncated"] is True
    assert query_context["row_count"] == 1001
    assert len(result.queries[0].result_rows) == 1000


@pytest.mark.parametrize(
    "question,dataset", [(" ", "synthetic_ecommerce"), ("Question?", "missing")]
)
def test_invalid_inputs_do_not_create_a_run(question, dataset):
    agent, ledger = analyze(Provider())
    with pytest.raises(ValueError):
        asyncio.run(agent.analyze(question, dataset))
    assert ledger.run is None
