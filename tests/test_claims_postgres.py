"""Atomic claim snapshots, isolation, fallback coverage and CLI reload on PostgreSQL."""

import asyncio
import json
from hashlib import sha256
from uuid import uuid4

import psycopg
import pytest
from pydantic import ValidationError

from app.__main__ import main
from app.agents.extractor import bind_extraction
from app.claims.contracts import ClaimReview
from app.claims.service import ClaimReviewer
from app.config import Settings, get_settings
from app.datasets import get_dataset
from app.ledger import Ledger, LedgerError
from app.models import ClaimType, EvidenceReference, NarrativeDraft, Run
from app.providers import ProviderUnavailableError
from app.sandbox.executor import SandboxedExecutor
from app.schema import SchemaInspector
from app.verify.models import Tier1Result
from app.verify.numeric import match_claim
from app.verify.tier1 import assess_query
from bench.check_phase4 import full_run
from bench.claim_cases import demo_case

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def settings(request):
    if not request.config.getoption("--postgres"):
        pytest.skip("Use --postgres for claim ledger integration")
    settings = Settings()
    Ledger(settings.database_url).initialize()
    return settings


def prepared_review(settings):
    ledger = Ledger(settings.database_url)
    case, extraction = demo_case()
    dataset = get_dataset(case.dataset)
    run = Run(question=case.question, dataset=case.dataset)
    ledger.create(run, provider_mode="fixture")
    ledger.start(run.id)
    executor = SandboxedExecutor(settings.analytics_database_url)
    query = executor.execute(case.sql, dataset, run.id)
    ledger.save_query(query)
    ledger.finish(run.id, narrative=NarrativeDraft(text=case.narrative))
    rederived = executor.execute(case.sql, dataset, run.id, role="rederived")
    assessment = assess_query(
        query,
        SchemaInspector(settings.analytics_database_url).inspect(dataset),
        rederived,
        question=case.question,
    )
    assert assessment.decision == "pass"
    claims = bind_extraction(case.narrative, extraction, query)
    verdicts = [match_claim(claim, query, dataset.id, assessment) for claim in claims]
    review = ClaimReview(
        run_id=run.id,
        primary_query_id=query.id,
        narrative_sha256=sha256(case.narrative.encode()).hexdigest(),
        extraction_mode="fixture",
        claims=claims,
        verdicts=verdicts,
        assessment=assessment,
        rederived=rederived,
    )
    return ledger, review


def test_full_pipeline_saves_every_claim_and_all_three_verdict_styles(settings):
    result = asyncio.run(full_run(settings))
    assert result.verification_status == "mechanical_claims_checked"
    assert len(result.claims) == len(result.verdicts) == 3
    assert len(result.queries) == 2
    assert result.verdicts[0].evidence_refs[-1].query_id == result.queries[1].id
    with psycopg.connect(settings.database_url.get_secret_value()) as connection:
        row = connection.execute(
            "SELECT assessment FROM verity.claim_reviews WHERE run_id=%s", (result.run.id,)
        ).fetchone()
        assert row[0]["decision"] == "pass"
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM verity.claims c "
                "LEFT JOIN verity.verdicts v ON v.claim_id=c.id "
                "WHERE c.run_id=%s AND v.claim_id IS NULL",
                (result.run.id,),
            ).fetchone()[0]
            == 0
        )


def test_omitted_claim_fails_closed_and_saves_the_entire_narrative(settings):
    result = asyncio.run(full_run(settings, omit_causal=True))
    assert result.verification_status == "claim_checks_failed"
    assert result.claims[0].text == result.narrative.text
    assert result.verdicts[0].status == "unverifiable"
    assert result.claim_review_error.startswith("claim_extraction_failed")


def test_foreign_evidence_rolls_back_rederived_query_and_all_review_rows(settings):
    ledger, review = prepared_review(settings)
    review.verdicts[0].evidence_refs.append(EvidenceReference(query_id=uuid4()))
    with pytest.raises(LedgerError, match="another run"):
        ledger.save_review(review)
    saved = ledger.get(review.run_id)
    assert saved.verification_status == "not_run"
    assert len(saved.queries) == 1 and saved.claims == [] and saved.verdicts == []
    with psycopg.connect(settings.database_url.get_secret_value()) as connection:
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM verity.claim_reviews WHERE run_id=%s", (review.run_id,)
            ).fetchone()[0]
            == 0
        )
    review.verdicts[0].evidence_refs.pop()
    ledger.save_review(review)
    assert len(ledger.get(review.run_id).queries) == 2
    with pytest.raises(LedgerError, match="unreviewed"):
        ledger.save_review(review)


def test_stale_narrative_and_wrong_provider_mode_cannot_save_review(settings):
    ledger, review = prepared_review(settings)
    stale = review.model_copy(update={"narrative_sha256": "wrong"})
    with pytest.raises(LedgerError, match="Narrative changed"):
        ledger.save_review(stale)
    wrong_mode = review.model_copy(update={"extraction_mode": "live"})
    with pytest.raises(LedgerError, match="provider mode"):
        ledger.save_review(wrong_mode)
    assert ledger.get(review.run_id).verification_status == "not_run"


def test_provider_failure_retains_one_unverifiable_narrative_and_snapshot(settings):
    ledger, review = prepared_review(settings)

    class SimulatedProviderError(ProviderUnavailableError):
        message = "private provider detail must not be saved"

    class UnavailableExtractor:
        async def extract(self, *args):
            raise SimulatedProviderError()

    class Inspector:
        def inspect(self, dataset):
            return None

    class Verifier:
        async def verify(self, *args):
            return Tier1Result(assessment=review.assessment, rederived=review.rederived)

    result = asyncio.run(
        ClaimReviewer(
            UnavailableExtractor(), Verifier(), Inspector(), ledger, mode="fixture"
        ).review(review.run_id)
    )
    assert result.verification_status == "claim_checks_failed"
    assert len(result.claims) == len(result.verdicts) == 1
    assert result.claims[0].text == result.narrative.text
    assert "private provider detail" not in result.model_dump_json()
    assert ledger.get_review(review.run_id).verdicts == result.verdicts


@pytest.mark.parametrize(
    "corruption",
    ["missing_verdict", "wrong_claim_run", "missing_binding", "causal_support", "bad_cell"],
)
def test_invalid_snapshots_are_rejected_without_partial_records(settings, corruption):
    ledger, review = prepared_review(settings)
    if corruption == "missing_verdict":
        review.verdicts.pop()
    elif corruption == "wrong_claim_run":
        review.claims[0].run_id = uuid4()
    elif corruption == "missing_binding":
        review.claims[0].referenced_cells = []
    elif corruption == "causal_support":
        review.claims[0].type = ClaimType.CAUSAL
    else:
        # All three structures share the binding, so contract validation still passes.
        review.claims[0].referenced_cells[0].row_index = 999
        review.claims[0].assertions[0].cells[0].row_index = 999
        review.verdicts[0].evidence_refs[0].cell.row_index = 999
    with pytest.raises((ValidationError, LedgerError)):
        ledger.save_review(review)
    assert len(ledger.get(review.run_id).queries) == 1
    assert ledger.get(review.run_id).claims == []


def test_analytics_role_cannot_read_or_write_claim_tables(settings):
    for table in ("claims", "verdicts", "claim_reviews"):
        for operation in (f"SELECT * FROM verity.{table}", f"DELETE FROM verity.{table}"):
            with psycopg.connect(settings.analytics_database_url.get_secret_value()) as connection:
                connection.execute("SET TRANSACTION READ WRITE")
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    connection.execute(operation)


def test_cli_claims_and_reload_are_identical(settings, capsys):
    get_settings.cache_clear()
    assert main(["analyze", "--fixture-case", "claim_ledger_demo", "--claims"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert len(result["claims"]) == len(result["verdicts"]) == 3
    assert main(["show-run", result["run"]["id"]]) == 0
    assert json.loads(capsys.readouterr().out) == result
    get_settings.cache_clear()
