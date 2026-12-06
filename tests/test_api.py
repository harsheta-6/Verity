import json
from contextlib import asynccontextmanager

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.application import create_app
from app.api.models import ActionDecision, StartRun
from app.config import Settings
from bench.benchmark_view import summarize


@pytest.fixture
def local_app(monkeypatch):
    from app.ledger import Ledger

    monkeypatch.setattr(Ledger, "initialize", lambda _: None)
    settings = Settings(
        _env_file=None,
        database_url="postgresql://verity_owner:x@localhost/db",
        analytics_database_url="postgresql://verity_analytics:x@localhost/db",
    )
    app = create_app(settings)

    @asynccontextmanager
    async def offline_lifespan(app):
        yield

    app.router.lifespan_context = offline_lifespan
    return app


@pytest.mark.parametrize(
    "payload",
    [
        {"mode": "fixture", "question": "Pretend to answer my own question"},
        {"mode": "fixture", "dataset": "uci_bank_marketing"},
        {"mode": "live"},
        {"mode": "live", "question": " "},
        {"mode": "live", "question": "x" * 4001},
        {"mode": "other"},
        {"max_retries": 3},
        {"max_retries": True},
        {"gate_result": "allowed"},
    ],
)
def test_start_run_does_not_allow_fixture_misrepresentation_or_overrides(payload):
    with pytest.raises(ValidationError):
        StartRun.model_validate(payload)


def test_live_and_fixture_requests_are_explicit_and_bounded():
    assert StartRun().mode == "fixture"
    assert StartRun(mode="live", question="Count contacts", dataset="uci_bank_marketing").question
    with pytest.raises(ValidationError):
        ActionDecision(expected_version=-1, actor="human", reason="Review")


def test_configuration_exposes_capabilities_and_request_token_without_credentials(local_app):
    with TestClient(local_app) as client:
        response = client.get("/api/config")
    assert response.status_code == 200
    data = response.json()
    assert data["local_only"] and data["simulation_only"] and not data["live_available"]
    assert len(data["datasets"]) == 2 and len(data["csrf_token"]) > 30
    assert "postgresql" not in response.text and "verity_owner" not in response.text


def test_static_application_is_packaged_and_has_no_inline_active_content(local_app):
    with TestClient(local_app) as client:
        response = client.get("/")
        script, style = client.get("/assets/app.js"), client.get("/assets/app.css")
        missing = client.get("/assets/.env")
    assert "Claim ledger" in response.text and "evidence-dialog" in response.text
    assert script.status_code == style.status_code == 200 and missing.status_code == 422
    assert "innerHTML" not in script.text and "eval(" not in script.text
    assert "script-src 'self'" in response.headers["content-security-policy"]
    assert response.headers["cache-control"] == "no-store"
    assert "'unsafe-inline'" not in response.headers["content-security-policy"]


@pytest.mark.parametrize(
    "headers", [{}, {"X-Verity-Token": "wrong"}, {"Origin": "https://hostile.invalid"}]
)
def test_mutations_require_the_local_request_token(local_app, headers):
    with TestClient(local_app) as client:
        response = client.post("/api/runs", json={}, headers=headers)
    assert response.status_code == 403


def test_cross_origin_and_untrusted_hosts_are_rejected(local_app):
    with TestClient(local_app) as client:
        token = client.get("/api/config").json()["csrf_token"]
        response = client.post(
            "/api/runs",
            json={},
            headers={"Origin": "https://evil.invalid", "X-Verity-Token": token},
        )
        host = client.get("/api/config", headers={"Host": "evil.invalid"})
    assert response.status_code == 403 and host.status_code == 400
    assert "access-control-allow-origin" not in response.headers


def test_bad_inputs_and_live_unconfigured_errors_do_not_echo_input(local_app):
    with TestClient(local_app) as client:
        headers = {"X-Verity-Token": client.get("/api/config").json()["csrf_token"]}
        invalid = client.post("/api/runs", json={"question": "secret marker"}, headers=headers)
        live = client.post(
            "/api/runs", json={"mode": "live", "question": "Count orders"}, headers=headers
        )
        oversized = client.post("/api/runs", json={"question": "secret" * 4000}, headers=headers)
        not_json = client.post("/api/runs", content="x", headers=headers)
    assert invalid.status_code == 422 and "secret marker" not in invalid.text
    assert live.status_code == 503 and oversized.status_code == 413 and not_json.status_code == 415


def test_benchmark_endpoint_separates_model_free_and_fixture_assisted_metrics(local_app):
    with TestClient(local_app) as client:
        data = client.get("/api/benchmarks").json()
    assert data["metrics"]["static"]["catch_rate_percent"] == 79.4118
    assert data["metrics"]["combined"]["catch_rate_percent"] == 100.0
    assert (
        data["metrics_with_equivalent_controls"]["static"]["false_positive_rate_percent"] == 6.6667
    )
    assert data["live_model_validation"] == "deferred_by_user"


def test_bundled_benchmark_matches_its_measured_source():
    from importlib.resources import files
    from pathlib import Path

    saved = json.loads(files("bench").joinpath("benchmark-summary.json").read_text())
    assert saved == summarize(Path("docs/verification-benchmark.json"))


def test_api_requires_both_database_connections():
    with pytest.raises(ValueError):
        create_app(Settings(_env_file=None))
