import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import psycopg
import pytest
from fastapi.testclient import TestClient

from app.api.application import create_app
from app.api.models import JobRecord, StartRun
from app.api.store import JobStore
from app.config import Settings
from app.ledger import Ledger, LedgerError
from app.models import Run
from app.retry.ledger import RetryLedger
from app.retry.models import RetrySession

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def settings(request):
    if not request.config.getoption("--postgres"):
        pytest.skip("Use --postgres for API integration")
    settings = Settings()
    Ledger(settings.database_url).initialize()
    return settings


@pytest.fixture
def client(settings):
    with TestClient(create_app(settings)) as client:
        client.headers["X-Verity-Token"] = client.get("/api/config").json()["csrf_token"]
        yield client


def completed(client, job_id):
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        response = client.get(f"/api/runs/{job_id}")
        assert response.status_code == 200, response.text
        data = response.json()
        if data["job"]["status"] in ("completed", "failed", "cancelled"):
            assert data["job"]["status"] == "completed", data
            return data
        time.sleep(0.1)
    session = data["history"]["session"]["status"] if data["history"] else "not_started"
    pytest.fail(f"Fixture API job exceeded 45s: job={data['job']['status']}, session={session}")


@pytest.fixture
def result(client):
    response = client.post("/api/runs", json={})
    assert response.status_code == 202
    return completed(client, response.json()["id"])


def test_worked_example_preserves_wrong_claim_causal_caveat_retry_and_outbox(client, result):
    attempts = result["history"]["attempts"]
    assert result["history"]["session"]["status"] == "succeeded" and len(attempts) == 2
    assert {v["status"] for v in attempts[0]["analysis"]["verdicts"]} == {
        "supported",
        "contradicted",
        "unverifiable",
    }
    assert all(v["status"] == "supported" for v in attempts[1]["analysis"]["verdicts"])
    assert attempts[1]["input_feedback"]["source_run_id"] == attempts[0]["analysis"]["run"]["id"]
    assert {action["outbox"]["state"] for action in result["actions"]} == {"blocked", "ready"}
    ready = next(item for item in result["actions"] if item["outbox"]["state"] == "ready")
    blocked = next(item for item in result["actions"] if item["outbox"]["state"] == "blocked")
    assert ready["request"]["supersedes_action_id"] == blocked["action"]["id"]
    assert ready["action"]["payload"]["simulation_only"]
    assert len(result["reports"]) == 2
    assert client.get(f"/api/runs/{result['job']['id']}").json() == result


def test_sse_replays_ordered_events_and_resumes_without_repeating(client, result):
    path = f"/api/runs/{result['job']['id']}/events"
    response = client.get(path)
    assert response.status_code == 200 and response.headers["content-type"].startswith(
        "text/event-stream"
    )
    ids = [int(line[4:]) for line in response.text.splitlines() if line.startswith("id: ")]
    assert ids == list(range(1, len(ids) + 1))
    for stage in (
        "sql_written",
        "query_executed",
        "claims_extracted",
        "verdicts_ready",
        "action_blocked",
        "action_gated",
    ):
        assert stage in response.text
    assert "event: end" in response.text
    resumed = client.get(path, headers={"Last-Event-ID": str(ids[-2])})
    assert [int(line[4:]) for line in resumed.text.splitlines() if line.startswith("id: ")] == ids[
        -1:
    ]
    assert client.get(path, headers={"Last-Event-ID": "invalid"}).status_code == 422
    assert client.get(path, headers={"Last-Event-ID": "-1"}).status_code == 422


def test_high_risk_draft_cannot_simulate_until_explicit_versioned_approval(client, result):
    final = result["history"]["attempts"][-1]["analysis"]
    response = client.post(
        f"/api/analyses/{final['run']['id']}/actions",
        json={
            "kind": "ticket",
            "target": "finance_review",
            "evidence_claim_ids": [claim["id"] for claim in final["claims"]],
        },
    )
    assert response.status_code == 201
    record = response.json()
    assert (
        record["outbox"]["state"] == "awaiting_approval"
        and record["adversarial"]["outcome"] == "clear"
    )
    path = f"/api/actions/{record['action']['id']}"
    decision = {
        "expected_version": 0,
        "actor": "fixture-operator",
        "reason": "Reviewed saved evidence",
    }
    assert client.post(path + "/simulate", json=decision).status_code == 409
    assert client.post(path + "/approve", json=decision).json()["outbox"]["state"] == "ready"
    assert client.post(path + "/reject", json=decision).status_code == 409
    decision["expected_version"] = 1
    simulated = client.post(path + "/simulate", json=decision).json()
    assert simulated["outbox"]["state"] == "simulated"
    assert len(client.post(path + "/simulate", json=decision).json()["events"]) == 3
    assert client.get(path).json() == simulated


def test_rejection_is_terminal_and_approval_actor_is_required(client, result):
    final = result["history"]["attempts"][-1]["analysis"]
    record = client.post(
        f"/api/analyses/{final['run']['id']}/actions",
        json={
            "kind": "alert",
            "target": "external_review",
            "evidence_claim_ids": [claim["id"] for claim in final["claims"]],
        },
    ).json()
    path = f"/api/actions/{record['action']['id']}"
    assert (
        client.post(
            path + "/approve", json={"expected_version": 0, "actor": "system", "reason": "Bypass"}
        ).status_code
        == 422
    )
    decision = {"expected_version": 0, "actor": "fixture-operator", "reason": "Do not release"}
    rejected = client.post(path + "/reject", json=decision)
    assert rejected.json()["outbox"]["state"] == "rejected"
    assert client.post(path + "/approve", json=decision).status_code == 409


def test_evidence_reports_and_foreign_claims_are_bound_to_saved_source(client, result):
    first = result["history"]["attempts"][0]["analysis"]
    run_id = first["run"]["id"]
    claim = first["claims"][1]
    evidence = client.get(f"/api/analyses/{run_id}/claims/{claim['id']}")
    assert evidence.status_code == 200 and evidence.json()["verdict"]["status"] == "contradicted"
    assert len(evidence.json()["queries"]) >= 2
    assert client.get(f"/api/analyses/{run_id}/claims/{uuid4()}").status_code == 404
    assert client.get(f"/api/analyses/{run_id}").json() == first
    report = result["reports"][run_id]
    html = client.get(report["path"])
    assert html.status_code == 200 and "<del>" in html.text and "Cannot verify:" in html.text
    assert "script-src 'self'" not in html.headers["content-security-policy"]
    assert client.get(report["path"] + f"/claims/{claim['id']}").status_code == 200
    saved = client.get(f"/api/reports/{report['id']}").json()
    assert saved["snapshot"]["analysis"] == first
    assert client.post(f"/api/analyses/{run_id}/reports", json={}).json()["id"] == report["id"]


def test_retry_budget_exhaustion_stays_visible_and_actions_can_be_disabled(client):
    response = client.post("/api/runs", json={"max_retries": 0, "draft_alert": False})
    data = completed(client, response.json()["id"])
    assert data["history"]["session"]["status"] == "exhausted"
    assert len(data["history"]["attempts"]) == 1 and not data["actions"]


def test_unknown_identifiers_and_unreviewed_report_fail_safely(client, settings):
    unknown = str(uuid4())
    for path in (
        f"/api/runs/{unknown}",
        f"/api/runs/{unknown}/events",
        f"/api/analyses/{unknown}",
        f"/api/actions/{unknown}",
        f"/api/reports/{unknown}",
    ):
        assert client.get(path).status_code == 404
    assert client.get("/api/runs/not-a-uuid").status_code == 422


def test_bounded_concurrency_and_shutdown_settle_durable_jobs(settings):
    async def stalled(*args):
        await asyncio.Event().wait()

    ids = []
    with TestClient(create_app(settings, runner=stalled)) as client:
        client.headers["X-Verity-Token"] = client.get("/api/config").json()["csrf_token"]
        for _ in range(2):
            response = client.post("/api/runs", json={})
            assert response.status_code == 202
            ids.append(UUID(response.json()["id"]))
        assert client.post("/api/runs", json={}).status_code == 429
    store = JobStore(Ledger(settings.database_url))
    assert all(store.get(job_id).status == "cancelled" for job_id in ids)


def test_failed_background_work_is_persisted_without_raw_exception_text(settings):
    async def broken(*args):
        raise RuntimeError("secret internal diagnostic")

    with TestClient(create_app(settings, runner=broken)) as client:
        client.headers["X-Verity-Token"] = client.get("/api/config").json()["csrf_token"]
        job_id = client.post("/api/runs", json={}).json()["id"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            response = client.get(f"/api/runs/{job_id}")
            if response.json()["job"]["status"] == "failed":
                break
            time.sleep(0.05)
        assert response.json()["job"]["status"] == "failed"
        assert "secret internal" not in response.text
        assert "event: end" in client.get(f"/api/runs/{job_id}/events").text


def test_startup_recovers_interrupted_sessions_and_only_one_worker_can_own_state(settings):
    ledger = Ledger(settings.database_url)
    store = JobStore(ledger)
    job = JobRecord(request=StartRun())
    store.create(job)
    history = RetryLedger(ledger)
    session = RetrySession(
        id=job.id, question="Interrupted", dataset="synthetic_ecommerce", provider_mode="fixture"
    )
    history.create(session)
    history.add_attempt(
        session.id, 0, Run(question=session.question, dataset=session.dataset), None
    )
    with TestClient(create_app(settings)):
        assert store.get(job.id).status == "failed"
        saved = history.get(job.id)
        assert (
            saved.session.status == "cancelled"
            and saved.attempts[0].analysis.run.status == "failed"
        )
        with pytest.raises(RuntimeError, match="already owns"):
            with TestClient(create_app(settings)):
                pytest.fail("Second worker acquired the API database lock")


def test_progress_sequences_serialize_and_terminal_jobs_reject_edits(settings):
    store = JobStore(Ledger(settings.database_url))
    job = JobRecord(request=StartRun())
    store.create(job)
    with ThreadPoolExecutor(max_workers=3) as workers:
        list(workers.map(lambda _: store.append(job.id, "test", "Concurrent event"), range(6)))
    assert [item.sequence for item in store.events(job.id)] == list(range(1, 8))
    store.transition(job.id, "failed", error="Fixture cleanup")
    with pytest.raises(LedgerError):
        store.append(job.id, "late", "Cannot append")
    with pytest.raises(LedgerError):
        store.transition(job.id, "running")


@pytest.mark.parametrize("table", ["api_jobs", "api_events"])
def test_api_job_and_progress_tables_are_private(settings, table):
    with psycopg.connect(settings.analytics_database_url.get_secret_value()) as connection:
        connection.execute("SET TRANSACTION READ WRITE")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute(f"SELECT * FROM verity.{table}")
        connection.rollback()
