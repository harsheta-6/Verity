import asyncio
import json
from uuid import uuid4

import pytest

from app.__main__ import main
from app.config import Settings, get_settings
from app.ledger import Ledger, LedgerError
from app.models import EvidenceReference
from app.verify.routing_models import OutlierCheck
from app.verify.statistical_models import OutlierRule
from bench.check_verification import full_review, semantic_corpus, statistical_corpus
from bench.verification_cases import statistical_cases

pytestmark = pytest.mark.postgres


@pytest.fixture(scope="module")
def settings(request):
    if not request.config.getoption("--postgres"):
        pytest.skip("Use --postgres for routed verification integration")
    settings = Settings()
    Ledger(settings.database_url).initialize()
    return settings


def test_routed_review_retains_tier_traces_and_all_three_verdict_styles(settings):
    analysis, review = asyncio.run(full_review(settings))
    assert analysis.verification_status == "routed_claims_checked"
    assert len(review.routes) == len(analysis.claims) == len(analysis.verdicts) == 4
    assert [verdict.tier for verdict in analysis.verdicts] == [1, 1, 1, 3]
    assert [verdict.status for verdict in analysis.verdicts] == [
        "supported",
        "contradicted",
        "unverifiable",
        "supported",
    ]
    assert review.routes[2].reason == "causal_policy" and review.routes[2].judge is None
    assert review.routes[3].judge_model != review.routes[3].analyst_model


@pytest.mark.parametrize(
    "case_id,status", [("upper_tail_spike", "unverifiable"), ("constant_mean", "supported")]
)
def test_statistical_evidence_and_decisions_round_trip_atomically(settings, case_id, status):
    item = next(item for item in statistical_cases() if item["id"] == case_id)
    analysis, review = asyncio.run(full_review(settings, item))
    assert analysis.verdicts[0].tier == 2 and analysis.verdicts[0].status == status
    assert len(analysis.queries) == 3 and len(review.statistical_queries) == 1
    source = review.statistical_queries[0]
    assert source.role == "statistical" and source.run_id == analysis.run.id
    assert source.id == review.routes[0].statistics[0].query_ids[0]
    assert source.executed_sql is not None
    if case_id == "upper_tail_spike":
        summary = review.routes[0].statistics[0].outlier_groups[0]
        assert summary.full_mean == 101 and summary.trimmed_mean == 1


def test_invalid_reference_in_intermediate_trace_rolls_back_all_added_evidence(
    settings, monkeypatch
):
    captured = []
    original = Ledger.save_review

    def tampered(self, review):
        captured.append(review.run_id)
        review.routes[0].mechanical.evidence_refs.append(EvidenceReference(query_id=uuid4()))
        original(self, review)

    monkeypatch.setattr(Ledger, "save_review", tampered)
    with pytest.raises(LedgerError, match="another run"):
        asyncio.run(full_review(settings, statistical_cases()[3]))
    analysis = Ledger(settings.database_url).get(captured[0])
    assert analysis.verification_status == "not_run"
    assert len(analysis.queries) == 1 and analysis.claims == []


def test_unsafe_statistical_sql_is_blocked_and_saved_as_unavailable_evidence(settings):
    case = next(item for item in statistical_cases() if item["id"] == "constant_mean")
    plan = OutlierCheck(sql="DELETE FROM customers", rule=OutlierRule(value_column=0))
    analysis, review = asyncio.run(full_review(settings, case, planner=lambda *_: [plan]))
    assert analysis.verdicts[0].status == "unverifiable"
    query = review.statistical_queries[0]
    assert query.error.startswith("sql_rejected:") and query.executed_sql is None
    assert review.routes[0].statistics[0].decision == "inconclusive"


def test_new_risk_and_semantic_corpora_keep_safe_controls_and_causal_abstention(settings):
    statistics = asyncio.run(statistical_corpus(settings))
    assert statistics["risk_cases"] == statistics["tier_2_additional_risk_flags"] == 8
    assert statistics["safe_controls"] == 4 and statistics["false_positive_controls"] == 0
    semantics = asyncio.run(semantic_corpus(settings))
    assert (
        semantics["tier_3_additional_supported"] == semantics["tier_3_additional_contradicted"] == 2
    )
    assert semantics["causal_provider_calls"] == semantics["false_supports"] == 0


def test_cli_routed_analysis_and_detailed_review_reload(settings, capsys):
    get_settings.cache_clear()
    assert main(["analyze", "--fixture-case", "tiered_ledger_demo", "--verify"]) == 0
    analysis = json.loads(capsys.readouterr().out)
    run_id = analysis["run"]["id"]
    assert main(["show-review", run_id]) == 0
    snapshot = json.loads(capsys.readouterr().out)
    assert snapshot["verdicts"] == analysis["verdicts"]
    assert len(snapshot["routes"]) == 4
    assert main(["show-run", run_id]) == 0
    assert json.loads(capsys.readouterr().out) == analysis
    get_settings.cache_clear()
