import asyncio
from contextlib import asynccontextmanager
from threading import Event
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.application import create_app
from app.api.jobs import JobManager
from app.api.models import StartRun
from app.async_tasks import complete_on_cancel
from app.config import Settings
from app.ledger import Ledger

PASSWORD = "a-long-fixture-password-for-testing"


@pytest.mark.parametrize(
    "options",
    [
        {"bind_host": "0.0.0.0"},
        {"bind_host": "0.0.0.0", "access_mode": "password", "operator_password": PASSWORD},
        {"access_mode": "password", "operator_password": "short-secret"},
        {"access_mode": "password", "operator_password": " " * 24},
        {"operator_username": "user:name"},
        {"operator_username": " "},
        {"public_origin": "https://example.test"},
        {
            "public_origin": "http://example.test",
            "access_mode": "password",
            "operator_password": PASSWORD,
        },
        {"public_origin": "http://secret:credentials@127.0.0.1:8001"},
        {"public_origin": "http://localhost/path"},
        {"public_origin": "http://localhost/?query=secret"},
    ],
)
def test_runtime_rejects_unsafe_access_configuration(options):
    with pytest.raises(ValidationError) as caught:
        Settings(_env_file=None, **options)
    assert "short-secret" not in str(caught.value)
    assert "secret:credentials" not in str(caught.value)


def test_password_access_and_canonical_origin_behind_tls(monkeypatch):
    settings = Settings(
        _env_file=None,
        database_url="postgresql://verity_owner:x@localhost/db",
        analytics_database_url="postgresql://verity_analytics:x@localhost/db",
        bind_host="0.0.0.0",
        access_mode="password",
        operator_password=PASSWORD,
        public_origin="https://example.test",
        model_api_key="fixture-not-live",
        judge_model_name="different-model",
    )
    app = create_app(settings)

    @asynccontextmanager
    async def offline_lifespan(app):
        yield

    app.router.lifespan_context = offline_lifespan
    monkeypatch.setattr(Ledger, "get", lambda _, run_id: SimpleNamespace(provider_mode="live"))
    with TestClient(app, base_url="http://example.test") as client:
        for path in (
            "/",
            "/api/config",
            "/assets/app.js",
            f"/reports/{uuid4()}",
            f"/api/reports/{uuid4()}",
        ):
            response = client.get(path)
            assert response.status_code == 401 and response.headers["www-authenticate"].startswith(
                "Basic"
            )
        assert client.get("/healthz", headers={"Host": "127.0.0.1:8001"}).json() == {"status": "ok"}
        assert client.head("/healthz").status_code == 401
        assert client.get("/", headers={"Authorization": "Basic %invalid%"}).status_code == 401
        assert client.get("/", auth=("operator", "wrong")).status_code == 401
        client.auth = ("operator", PASSWORD)
        config = client.get("/api/config").json()
        assert not config["live_available"] and not config["local_only"]
        assert PASSWORD not in str(config)
        client.headers["X-Verity-Token"] = config["csrf_token"]
        assert (
            client.get(
                "/", headers={"Host": "evil.invalid", "X-Forwarded-Host": "example.test"}
            ).status_code
            == 400
        )
        assert (
            client.post(
                "/api/runs",
                json={},
                headers={"Origin": "http://example.test", "X-Forwarded-Proto": "https"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/runs", json={"mode": "invalid"}, headers={"Origin": "https://example.test"}
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/runs",
                json={"mode": "live", "question": "Count orders"},
                headers={"Origin": "https://example.test"},
            ).status_code
            == 503
        )
        assert (
            client.post(
                f"/api/analyses/{uuid4()}/actions",
                json={
                    "kind": "alert",
                    "target": "regional_lead",
                    "evidence_claim_ids": [str(uuid4())],
                },
                headers={"Origin": "https://example.test"},
            ).status_code
            == 503
        )


def test_job_deadline_waits_for_inflight_evidence_before_terminal_status():
    changes = []
    release = Event()
    settled = Event()

    def write_evidence():
        assert release.wait(3)
        settled.set()

    def transition(job_id, status, *, error=None):
        if status == "failed":
            assert settled.is_set()
        changes.append((status, error))

    async def runner(*args):
        await complete_on_cancel(asyncio.to_thread(write_evidence))

    async def exercise():
        manager = JobManager(
            Settings(_env_file=None, workflow_timeout_seconds=0.025),
            SimpleNamespace(ledger=None, create=lambda job: None, transition=transition),
            runner=runner,
        )
        job = await manager.start(StartRun())
        task = manager.tasks[job.id]
        await asyncio.sleep(0.1)
        assert changes == [("running", None)]
        release.set()
        await task

    asyncio.run(exercise())
    assert changes[-1][0] == "failed"
    assert "time limit" in changes[-1][1]
