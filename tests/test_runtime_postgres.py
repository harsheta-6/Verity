"""Scripted model responses exercised through the API against PostgreSQL."""

import asyncio
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api import workflow
from app.api.application import create_app
from app.api.store import JobStore
from app.cache import model_cache, schema_cache
from app.config import Settings
from app.ledger import Ledger
from app.providers import ChatCompletionProvider
from bench.seed_demo import ensure_demo

pytestmark = pytest.mark.postgres


@pytest.fixture
def settings(request):
    if not request.config.getoption("--postgres"):
        pytest.skip("Use --postgres for runtime integration")
    base = Settings()
    return Settings(
        **(
            base.model_dump()
            | {
                "model_api_key": "scripted-secret-marker",
                "model_base_url": "https://scripted-runtime.invalid/v1",
                "model_name": "scripted-analyst",
                "judge_model_name": "scripted-judge",
                "model_timeout_seconds": 0.5,
                "model_max_attempts": 1,
            }
        )
    )


@pytest.fixture
def stub_provider(monkeypatch):
    model_cache.clear()
    schema_cache.clear()

    def stub(respond):
        def create(config, *, purpose):
            async def handler(request):
                return await respond(request, purpose)

            return ChatCompletionProvider(
                config, purpose=purpose, transport=httpx.MockTransport(handler)
            )

        monkeypatch.setattr(workflow, "ChatCompletionProvider", create)

    yield stub
    model_cache.clear()
    schema_cache.clear()


def _reply(content):
    return httpx.Response(
        200,
        json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(content)}}]},
    )


def _run(client, question):
    client.headers["X-Verity-Token"] = client.get("/api/config").json()["csrf_token"]
    response = client.post(
        "/api/runs", json={"mode": "live", "question": question, "max_retries": 0}
    )
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        response = client.get(f"/api/runs/{job_id}")
        assert response.status_code == 200, response.text
        if response.json()["job"]["status"] in {"completed", "failed", "cancelled"}:
            events = client.get(f"/api/runs/{job_id}/events")
            return response.json(), events.text
        time.sleep(0.05)
    pytest.fail("Scripted API job did not finish")


@pytest.mark.parametrize(
    ("fault", "message"),
    [("rate", "rate limit"), ("malformed", "invalid structured output"), ("timeout", "timed out")],
)
def test_provider_fault_is_sanitized_in_exhausted_job(settings, stub_provider, fault, message):
    provider_requests = []

    async def respond(request, purpose):
        provider_requests.append(purpose)
        if fault == "rate":
            return httpx.Response(429, headers={"Retry-After": "15"}, text="upstream-secret")
        if fault == "malformed":
            return _reply({"unexpected": "upstream-secret"})
        raise httpx.ReadTimeout("upstream-secret")

    stub_provider(respond)
    with TestClient(create_app(settings)) as client:
        for _ in range(2):
            data, events = _run(client, "How many orders are there?")
            assert data["job"]["status"] == "completed"
            assert data["history"]["session"]["status"] == "exhausted"
            assert message in data["job"]["error"]
            assert "provider_failed" in events
            assert data["actions"] == [] and data["reports"] == {}
            assert "upstream-secret" not in json.dumps(data) + events
            assert "scripted-secret-marker" not in json.dumps(data) + events
    assert provider_requests == ["analyst", "analyst"]


@pytest.mark.parametrize(
    ("question", "sql", "narrative", "message", "truncated"),
    [
        (
            "Is revenue better?",
            "SELECT NULL AS clarification_required",
            "Which revenue measure and comparison periods should I use?",
            "more specific",
            False,
        ),
        (
            "What was the acquisition cost by marketing channel?",
            "SELECT NULL AS data_unavailable",
            "The dataset has no acquisition cost or marketing channel data.",
            "lacks data",
            False,
        ),
        (
            "Show the IDs of all orders",
            "SELECT id FROM orders ORDER BY id",
            "The result is a capped preview of the order IDs.",
            "row cap",
            True,
        ),
    ],
)
def test_incomplete_evidence_remains_unverified(
    settings, stub_provider, question, sql, narrative, message, truncated
):
    calls = []

    async def respond(request, purpose):
        schema = json.loads(request.content)["response_format"]["json_schema"]["name"]
        calls.append((purpose, schema))
        if schema == "SqlDraft":
            return _reply({"sql": sql})
        if schema == "NarrativeDraft":
            return _reply({"text": narrative})
        assert schema == "ExtractedClaims"
        return _reply(
            {
                "claims": [
                    {
                        "text": narrative,
                        "type": "other",
                        "source_span": {"start": 0, "end": len(narrative)},
                    }
                ]
            }
        )

    stub_provider(respond)
    with TestClient(create_app(settings)) as client:
        first, events = _run(client, question)
        second, _ = _run(client, question)
    assert (
        first["history"]["session"]["status"]
        == second["history"]["session"]["status"]
        == "exhausted"
    )
    assert message in first["job"]["error"] and message in events
    attempt, next_attempt = [item["history"]["attempts"][0]["analysis"] for item in (first, second)]
    assert {verdict["status"] for verdict in attempt["verdicts"]} == {"unverifiable"}
    assert {record["outbox"]["state"] for record in first["actions"]} == {"blocked"}
    assert [query["role"] for query in attempt["queries"]] == ["primary", "rederived"]
    for earlier, later in zip(attempt["queries"], next_attempt["queries"], strict=True):
        assert earlier["id"] != later["id"]
        assert earlier["truncated"] is truncated
        if truncated:
            assert earlier["row_count"] == 1001 and len(earlier["result_rows"]) == 1000
        else:
            assert earlier["result_rows"] == [[None]]
    assert calls.count(("analyst", "SqlDraft")) == calls.count(("rederiver", "SqlDraft")) == 1
    assert calls.count(("extractor", "ExtractedClaims")) == 2


def test_postgresql_timeout_and_deadline_preserve_evidence(settings, stub_provider):
    async def respond(request, purpose):
        payload = json.loads(request.content)
        contract = payload["response_format"]["json_schema"]["name"]
        if contract == "NarrativeDraft":
            await asyncio.sleep(30)
        assert contract == "SqlDraft"
        question = json.loads(payload["messages"][-1]["content"])["question"]
        sql = "SELECT COUNT(*) AS orders FROM orders"
        if question.startswith("Slow"):
            sql += " a CROSS JOIN orders b CROSS JOIN orders c"
        return _reply({"sql": sql})

    stub_provider(respond)
    with TestClient(create_app(settings)) as client:
        timed, events = _run(client, "Slow query for an order combination count")
    assert "SQL timed out" in timed["job"]["error"] and "query_timeout" in events
    assert timed["history"]["session"]["status"] == "exhausted"
    timed_query = timed["history"]["attempts"][0]["analysis"]["queries"][0]
    assert timed_query["error"].startswith("query_timeout:")
    assert timed["actions"] == []

    limited = Settings(
        **(settings.model_dump() | {"workflow_timeout_seconds": 8, "model_timeout_seconds": 20})
    )
    with TestClient(create_app(limited)) as client:
        stopped, events = _run(client, "Count order records")
    assert stopped["job"]["status"] == "failed" and "time limit" in stopped["job"]["error"]
    assert stopped["history"]["session"]["status"] == "cancelled"
    attempt = stopped["history"]["attempts"][0]["analysis"]
    assert attempt["run"]["status"] == "failed" and attempt["queries"][0]["result_rows"]
    assert stopped["actions"] == [] and "event: end" in events


def test_versioned_seed_is_reused_concurrently_and_exposed_on_startup(settings):
    async def concurrent_seed():
        return await asyncio.gather(ensure_demo(settings), ensure_demo(settings))

    first, second = asyncio.run(concurrent_seed())
    assert first == second and first.status == "completed"
    assert JobStore(Ledger(settings.database_url)).get(first.id) == first
    with TestClient(create_app(settings)) as client:
        config = client.get("/api/config").json()
        data = client.get(f"/api/runs/{first.id}").json()
    assert config["demo_job_id"] == str(first.id) and config["demo_seed_version"] >= 1
    assert data["history"]["session"]["status"] == "succeeded" and len(data["reports"]) == 2
    assert {record["outbox"]["state"] for record in data["actions"]} == {
        "blocked",
        "ready",
        "awaiting_approval",
    }
