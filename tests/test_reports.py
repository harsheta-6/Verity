from contextlib import contextmanager
from hashlib import sha256
from html import escape
from threading import Thread
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from app.agents.extractor import bind_extraction
from app.claims.contracts import ClaimReview
from app.models import AnalysisResult, NarrativeDraft, QueryRecord, Run
from app.reports.models import ReportRecord, ReportSnapshot, record_digest
from app.reports.renderer import CSP, STYLE, STYLE_HASH, render_evidence, render_report
from app.reports.server import make_server
from app.reports.store import ReportError
from app.verify.models import ComparisonResult, Tier1Assessment
from app.verify.numeric import match_claim
from bench.check_reports import PageLinks, check_links
from bench.claim_cases import demo_case


@pytest.fixture
def report():
    case, extraction = demo_case()
    run = Run(question=case.question, dataset=case.dataset, status="completed")
    query = QueryRecord(
        run_id=run.id,
        role="primary",
        sql=case.sql,
        executed_sql=case.sql + " LIMIT 1001",
        result_columns=["month", "revenue_cents"],
        result_rows=[["2025-05", "2400000"], ["2025-06", "1800000"]],
        row_count=2,
        runtime_ms=1.5,
    )
    claims = bind_extraction(case.narrative, extraction, query)
    assessment = Tier1Assessment(
        primary_query_id=query.id,
        decision="pass",
        comparison=ComparisonResult(status="agreed", reason="Hand-authored unit-test control"),
    )
    verdicts = [match_claim(claim, query, case.dataset, assessment) for claim in claims]
    analysis = AnalysisResult(
        run=run,
        queries=[query],
        narrative=NarrativeDraft(text=case.narrative),
        provider_mode="fixture",
        verification_status="mechanical_claims_checked",
        claims=claims,
        verdicts=verdicts,
    )
    review = ClaimReview(
        run_id=run.id,
        primary_query_id=query.id,
        narrative_sha256=sha256(case.narrative.encode()).hexdigest(),
        extraction_mode="fixture",
        claims=claims,
        verdicts=verdicts,
        assessment=assessment,
    )
    return ReportRecord(snapshot=ReportSnapshot(analysis=analysis, review=review))


class MemoryStore:
    def __init__(self, report):
        self.report = report

    def get(self, report_id):
        return self.report if report_id == self.report.id else None


@contextmanager
def viewer(store):
    server = make_server(store, port=0)
    worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    worker.start()
    try:
        with httpx.Client(
            base_url=f"http://127.0.0.1:{server.server_port}", timeout=5, trust_env=False
        ) as client:
            yield client
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


def test_report_contains_only_reviewed_claims_with_all_three_styles(report):
    page = render_report(report)
    assert "1 supported" in page and "1 contradicted" in page and "1 unverifiable" in page
    assert "<del>West revenue was 1,900,000" in page
    assert "1800000" in page and "Correction / verifier finding:" in page
    assert (
        "Cannot verify:" in page and "SQL and numeric matching cannot establish causality" in page
    )
    assert "live model validation deferred" in page and "Mechanical claim checks only" in page
    assert page.count('<article id="claim-') == 3
    assert len({report.evidence_path(claim.id) for claim in report.snapshot.review.claims}) == 3


def test_evidence_contains_query_rows_exact_numbers_citations_and_notes(report):
    claim = report.snapshot.review.claims[1]
    page = render_evidence(report, claim.id)
    assert escape(report.snapshot.analysis.queries[0].sql) in page
    assert "Executed SQL (sandbox limits applied)" in page
    assert "Saved primary result rows" in page and "1800000" in page
    assert "Verifier notes" in page and "Hand-authored unit-test control" in page
    assert "row 2, column 2" in page and 'class="cited"' in page
    assert "zero-based indices" in page and "Narrative SHA-256" in page


def test_unverifiable_evidence_still_contains_query_context_without_false_citations(report):
    page = render_evidence(report, report.snapshot.review.claims[2].id)
    assert "No direct verdict citations" in page and "Submitted SQL" in page


def test_missing_claim_and_foreign_report_claim_are_not_resolved(report):
    with pytest.raises(KeyError):
        render_evidence(report, uuid4())
    with pytest.raises(ValueError):
        report.evidence_path(uuid4())


@pytest.mark.parametrize(
    "corruption",
    [
        "unreviewed",
        "different_mode",
        "missing_verdict",
        "foreign_query",
        "missing_query",
        "changed_narrative",
        "missing_cell",
        "duplicate_query",
        "changed_verdict",
    ],
)
def test_inconsistent_snapshots_fail_closed(report, corruption):
    data = report.model_dump()
    analysis, review = data["snapshot"]["analysis"], data["snapshot"]["review"]
    if corruption == "unreviewed":
        analysis["verification_status"] = "not_run"
    elif corruption == "different_mode":
        analysis["provider_mode"] = "live"
    elif corruption == "missing_verdict":
        review["verdicts"].pop()
    elif corruption == "foreign_query":
        analysis["queries"][0]["run_id"] = uuid4()
    elif corruption == "missing_query":
        analysis["queries"].clear()
    elif corruption == "changed_narrative":
        analysis["narrative"]["text"] += " This sentence was never reviewed."
    elif corruption == "missing_cell":
        analysis["queries"][0]["result_rows"].pop()
        analysis["queries"][0]["row_count"] = 1
    elif corruption == "duplicate_query":
        analysis["queries"].append(analysis["queries"][0])
    else:
        analysis["verdicts"][0]["reason"] = "Changed since review"
    with pytest.raises(ValidationError):
        ReportRecord.model_validate(data)


def test_html_sql_result_reason_and_question_are_escaped(report):
    attack = '<script>alert("x")</script><img src=x onerror=alert(1)>'
    data = report.model_dump()
    analysis, review = data["snapshot"]["analysis"], data["snapshot"]["review"]
    analysis["run"]["question"] = attack
    analysis["queries"][0]["sql"] = attack
    analysis["queries"][0]["result_columns"][0] = attack
    analysis["queries"][0]["result_rows"][0][0] = attack
    analysis["verdicts"][0]["reason"] = attack
    review["verdicts"][0]["reason"] = attack
    changed = ReportRecord.model_validate(data)
    for page in (render_report(changed), render_evidence(changed, review["claims"][0]["id"])):
        assert attack not in page and escape(attack) in page
        assert not {"script", "img", "iframe", "form"} & {
            tag for tag, _ in PageLinks(page).elements
        }


def test_claim_text_itself_is_escaped(report):
    data = report.model_dump()
    analysis, review = data["snapshot"]["analysis"], data["snapshot"]["review"]
    attack = '<script>alert("x")</script>'
    narrative = analysis["narrative"]["text"] + attack
    analysis["narrative"]["text"] = narrative
    for source in (analysis, review):
        source["claims"][-1]["text"] += attack
        source["claims"][-1]["source_span"]["end"] = len(narrative)
    review["narrative_sha256"] = sha256(narrative.encode()).hexdigest()
    changed = ReportRecord.model_validate(data)
    assert escape(attack) in render_report(changed) and attack not in render_report(changed)


def test_csp_hash_matches_inline_style_and_no_active_content(report):
    import base64

    assert STYLE_HASH == base64.b64encode(sha256(STYLE.encode()).digest()).decode()
    assert f"'sha256-{STYLE_HASH}'" in CSP
    assert "'unsafe-inline'" not in CSP
    assert record_digest(report) == record_digest(
        ReportRecord.model_validate_json(report.model_dump_json())
    )


def test_http_all_links_and_fragment_anchors_work(report):
    with viewer(MemoryStore(report)) as client:
        results = check_links(client, str(client.base_url).rstrip("/"), report.path)
    assert results["pages"] == 4 and results["links_checked"] >= 12


def test_http_head_matches_get_and_restricts_content(report):
    with viewer(MemoryStore(report)) as client:
        response, head = client.get(report.path), client.head(report.path)
    assert head.status_code == 200 and not head.content
    assert head.headers["content-length"] == response.headers["content-length"]
    assert int(response.headers["content-length"]) == len(response.content)
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert response.headers["content-security-policy"] == CSP
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("method", ["POST", "PUT", "DELETE", "PATCH", "OPTIONS"])
def test_viewer_does_not_accept_mutations(report, method):
    with viewer(MemoryStore(report)) as client:
        response = client.request(method, report.path)
    assert response.status_code == 405 and response.headers["allow"] == "GET, HEAD"


@pytest.mark.parametrize(
    "path",
    [
        "/",
        "/.env",
        "/reports/../../.env",
        "/reports/not-a-uuid",
        "/reports/------------------------------------",
        "/reports/" + str(uuid4()),
        "/reports/{id}/claims/" + str(uuid4()),
        "/reports/{id}?file=.env",
        "/reports/{id}/claims/%3Cscript%3E",
        "/reports/{id}/extra",
    ],
)
def test_viewer_unknown_paths_are_not_found(report, path):
    with viewer(MemoryStore(report)) as client:
        response = client.get(path.replace("{id}", str(report.id)))
    assert response.status_code == 404


def test_storage_errors_are_sanitized(report):
    class BrokenStore:
        def get(self, report_id):
            raise ReportError("secret database password")

    with viewer(BrokenStore()) as client:
        response = client.get(report.path)
    assert response.status_code == 503 and "secret" not in response.text


@pytest.mark.parametrize("host,port", [("0.0.0.0", 8000), ("127.0.0.1", -1), ("127.0.0.1", 65536)])
def test_viewer_binding_is_local_and_valid(host, port):
    with pytest.raises(ValueError):
        make_server(None, host=host, port=port)
