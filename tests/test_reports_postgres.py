import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from app.__main__ import main
from app.config import Settings, get_settings
from app.ledger import Ledger
from app.models import Run
from app.reports.models import record_digest
from app.reports.renderer import render_evidence, render_report
from app.reports.store import ReportError, ReportStore
from bench.check_reports import check
from bench.check_verification import full_review
from bench.verification_cases import statistical_cases

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def settings(request):
    if not request.config.getoption("--postgres"):
        pytest.skip("Use --postgres for report integration")
    settings = Settings()
    Ledger(settings.database_url).initialize()
    return settings


@pytest.fixture
def source(settings):
    return asyncio.run(full_review(settings))[0]


def test_report_acceptance_with_all_styles_and_real_http_links(settings):
    result = asyncio.run(check(settings))
    assert result["passed"] and result["stable_on_reload"]
    assert result["verdict_counts"] == {"supported": 2, "contradicted": 1, "unverifiable": 1}
    assert result["http_checks"]["pages"] == 5


def test_snapshot_reloads_with_stable_urls_without_reading_source_again(
    settings, source, monkeypatch
):
    ledger = Ledger(settings.database_url)
    store = ReportStore(ledger)
    report = store.create(source.run.id)
    original_page = render_report(report)
    monkeypatch.setattr(ledger, "get", lambda *args: pytest.fail("Report reread mutable run"))
    assert store.create(source.run.id) == report
    reloaded = ReportStore(Ledger(settings.database_url)).get(report.id)
    assert reloaded == report and render_report(reloaded) == original_page
    assert reloaded.path == report.path
    assert record_digest(reloaded) == record_digest(report)
    for claim in report.snapshot.review.claims:
        assert render_evidence(reloaded, claim.id)


def test_concurrent_creation_produces_one_immutable_report(settings, source):
    store = ReportStore(Ledger(settings.database_url))
    with ThreadPoolExecutor(max_workers=3) as workers:
        reports = list(workers.map(lambda _: store.create(source.run.id), range(3)))
    assert all(report == reports[0] for report in reports)
    with store.ledger._connect() as connection:
        assert connection.execute(
            "SELECT count(*) FROM verity.reports WHERE run_id=%s", (source.run.id,)
        ).fetchone() == (1,)


def test_unreviewed_and_missing_runs_cannot_create_reports(settings):
    ledger = Ledger(settings.database_url)
    run = Run(question="No reviewed evidence", dataset="synthetic_ecommerce")
    ledger.create(run, provider_mode="fixture")
    store = ReportStore(ledger)
    with pytest.raises(ReportError, match="saved claim review"):
        store.create(run.id)
    with pytest.raises(ReportError, match="Run not found"):
        store.create(uuid4())
    assert store.get(uuid4()) is None
    with ledger._connect() as connection:
        assert connection.execute(
            "SELECT count(*) FROM verity.reports WHERE run_id=%s", (run.id,)
        ).fetchone() == (0,)


def test_report_tampering_fails_integrity_and_cannot_change_stable_id(settings, source):
    store = ReportStore(Ledger(settings.database_url))
    report = store.create(source.run.id)
    changed = report.model_dump(mode="json")
    changed["snapshot"]["analysis"]["run"]["question"] = "Tampered report question"
    with store.ledger._connect() as connection:
        connection.execute(
            "UPDATE verity.reports SET record=%s WHERE id=%s", (Jsonb(changed), report.id)
        )
    try:
        with pytest.raises(ReportError, match="integrity"):
            store.get(report.id)
        with pytest.raises(ReportError, match="integrity"):
            store.create(source.run.id)
    finally:
        with store.ledger._connect() as connection:
            connection.execute(
                "UPDATE verity.reports SET record=%s WHERE id=%s",
                (Jsonb(report.model_dump(mode="json")), report.id),
            )
    assert store.get(report.id) == report


def test_failed_extraction_report_remains_unverifiable(settings):
    from app.claims.contracts import ClaimReview
    from app.models import Claim, NarrativeDraft, TextSpan, Verdict

    ledger = Ledger(settings.database_url)
    run = Run(question="Fallback narrative", dataset="synthetic_ecommerce")
    ledger.create(run, provider_mode="fixture")
    ledger.start(run.id)
    from app.models import QueryRecord

    query = QueryRecord(
        run_id=run.id,
        role="primary",
        sql="SELECT 1 AS value",
        result_columns=["value"],
        result_rows=[[1]],
        row_count=1,
        runtime_ms=0.0,
    )
    ledger.save_query(query)
    narrative = "This narrative could not be extracted."
    ledger.finish(run.id, narrative=NarrativeDraft(text=narrative))
    from hashlib import sha256

    claim = Claim(
        run_id=run.id,
        text=narrative,
        type="other",
        linked_query=query.id,
        source_span=TextSpan(start=0, end=len(narrative)),
    )
    reason = "claim_extraction_failed: narrative retained as an unverifiable fallback"
    ledger.save_review(
        ClaimReview(
            run_id=run.id,
            primary_query_id=query.id,
            narrative_sha256=sha256(narrative.encode()).hexdigest(),
            extraction_mode="fixture",
            status="failed",
            claims=[claim],
            verdicts=[
                Verdict(
                    claim_id=claim.id, tier=1, status="unverifiable", confidence=0.0, reason=reason
                )
            ],
            error=reason,
        )
    )
    report = ReportStore(ledger).create(run.id)
    assert "Extraction failed" in render_report(report)
    assert "Cannot verify:" in render_evidence(report, claim.id)


def test_statistical_and_judge_evidence_notes_remain_visible(settings, source):
    store = ReportStore(Ledger(settings.database_url))
    report = store.create(source.run.id)
    semantic = next(claim for claim in report.snapshot.review.claims if claim.type == "other")
    semantic_page = render_evidence(report, semantic.id)
    assert "scripted-independent-judge" in semantic_page and "Tier 3" in semantic_page
    stats_source, _ = asyncio.run(full_review(settings, statistical_cases()[0]))
    statistical = store.create(stats_source.run.id)
    page = render_evidence(statistical, stats_source.claims[0].id)
    assert "Tier 2 sample_size" in page and "Statistical query" in page


@pytest.mark.parametrize(
    "operation", ["SELECT * FROM verity.reports", "DELETE FROM verity.reports"]
)
def test_analytics_role_cannot_read_or_modify_reports(settings, operation):
    with psycopg.connect(settings.analytics_database_url.get_secret_value()) as connection:
        connection.execute("SET TRANSACTION READ WRITE")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute(operation)
        connection.rollback()


def test_cli_create_and_reload_requires_no_model_or_analytics_credentials(
    settings, source, monkeypatch, capsys
):
    monkeypatch.setenv("VERITY_MODEL_API_KEY", "")
    monkeypatch.setenv("VERITY_ANALYTICS_DATABASE_URL", "")
    get_settings.cache_clear()
    try:
        assert main(["create-report", str(source.run.id)]) == 0
        created = json.loads(capsys.readouterr().out)
        assert created["path"] == f"/reports/{created['report_id']}"
        assert created["verdict_counts"]["contradicted"] == 1
        assert main(["show-report", created["report_id"]]) == 0
        assert json.loads(capsys.readouterr().out) == created
        assert main(["show-report", str(uuid4())]) == 1
        assert json.loads(capsys.readouterr().out)["error"] == "ReportError"
    finally:
        get_settings.cache_clear()
