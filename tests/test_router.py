import asyncio
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.agents.extractor import bind_extraction
from app.datasets import get_dataset
from app.models import Claim, QueryRecord, Verdict
from app.verify.models import ComparisonResult, Tier1Assessment
from app.verify.router import TierRouter
from app.verify.statistical import check_sample_sizes
from app.verify.statistical_models import SampleSizeRule
from bench.claim_cases import annotation, claim_cases, number

DATASET = get_dataset("synthetic_ecommerce")


def assessment(query, decision="pass"):
    return Tier1Assessment(
        primary_query_id=query.id,
        decision=decision,
        comparison=ComparisonResult(status="agreed", reason="Passing fixture control"),
    )


def bound(case="cents"):
    case = next(item for item in claim_cases() if item.id == case)
    query = case.query()
    return bind_extraction(case.paragraph, case.extraction, query)[0], query


class Approver:
    model_name = "judge-fixture"
    analyst_model = "analyst-fixture"

    def __init__(self):
        self.calls = 0

    async def judge(self, claim, primary):
        self.calls += 1
        return Verdict(
            claim_id=claim.id,
            tier=3,
            status="supported",
            confidence=0.99,
            reason="Fixture semantic approval",
            evidence_refs=[{"query_id": primary.id}],
        )


class Runner:
    def __init__(self, query, count):
        self.calls = 0
        self.query = QueryRecord(
            run_id=query.run_id,
            role="statistical",
            sql="SELECT COUNT(*) FROM customers",
            result_columns=["n"],
            result_rows=[[count]],
            row_count=1,
            runtime_ms=0,
        )

    async def run(self, *args):
        self.calls += 1
        return [check_sample_sizes(self.query, SampleSizeRule(count_column=0))], [self.query]


@pytest.mark.parametrize(
    "case,expected",
    [
        ("cents", "supported"),
        ("money_drift", "contradicted"),
        ("causal", "unverifiable"),
        ("misclassified_causal", "unverifiable"),
        ("missing_evidence", "unverifiable"),
    ],
)
def test_mechanical_checks_always_run_and_settled_claims_skip_later_tiers(case, expected):
    claim, query = bound(case)
    judge = Approver()
    result = asyncio.run(TierRouter(judge).verify(claim, query, DATASET, assessment(query)))
    assert result.route.mechanical.tier == 1
    assert result.route.final.status == expected
    assert result.route.judge is None and judge.calls == 0


@pytest.mark.parametrize("decision", ["flagged", "inconclusive"])
def test_judge_cannot_override_untrusted_query_evidence(decision):
    claim, query = bound()
    judge = Approver()
    result = asyncio.run(
        TierRouter(judge).verify(claim, query, DATASET, assessment(query, decision))
    )
    assert result.route.final.status == "unverifiable"
    assert judge.calls == 0


def test_other_semantic_claim_routes_to_the_independent_judge():
    _, query = bound()
    claim = Claim(
        run_id=query.run_id, linked_query=query.id, text="The SQL aggregates revenue.", type="other"
    )
    judge = Approver()
    result = asyncio.run(TierRouter(judge).verify(claim, query, DATASET, assessment(query)))
    assert result.route.final.tier == 3 and result.route.final.status == "supported"
    assert judge.calls == 1
    assert result.route.judge_model != result.route.analyst_model


def test_missing_judge_abstains_without_discarding_the_mechanical_trace():
    _, query = bound()
    claim = Claim(
        run_id=query.run_id, linked_query=query.id, text="The SQL aggregates revenue.", type="other"
    )
    result = asyncio.run(TierRouter(None).verify(claim, query, DATASET, assessment(query)))
    assert result.route.final.status == "unverifiable"
    assert result.route.reason == "judge_unavailable"


def test_mean_requires_a_trusted_statistical_plan():
    claim, query = bound("precision")
    claim.text = "The mean is 1.000000000000000001."
    claim = bind_extraction(
        claim.text,
        annotation(
            claim.text, [(claim.text, "numeric", [number("1.000000000000000001", [(0, 0)])])]
        ),
        query,
    )[0]
    judge = Approver()
    result = asyncio.run(TierRouter(judge).verify(claim, query, DATASET, assessment(query)))
    assert result.route.statistical_state == "missing_plan"
    assert result.route.final.status == "unverifiable" and judge.calls == 0


@pytest.mark.parametrize(
    "count,status", [(100, "supported"), (1, "unverifiable"), (None, "unverifiable")]
)
def test_statistical_risk_blocks_approval_and_passing_checks_record_evidence(count, status):
    claim, query = bound()
    judge, runner = Approver(), Runner(query, count)
    router = TierRouter(judge, runner, statistics_planner=lambda *_: ["trusted test plan"])
    result = asyncio.run(router.verify(claim, query, DATASET, assessment(query)))
    assert result.route.final.tier == 2 and result.route.final.status == status
    assert runner.calls == 1 and judge.calls == 0
    assert result.queries[0].id == runner.query.id
    assert result.route.statistics[0].query_ids == (runner.query.id,)


def test_comparison_runs_statistics_before_judging():
    claim, query = bound("comparison")
    judge, runner = Approver(), Runner(query, 100)
    result = asyncio.run(
        TierRouter(judge, runner, lambda *_: ["trusted test plan"]).verify(
            claim, query, DATASET, assessment(query)
        )
    )
    assert runner.calls == judge.calls == 1
    assert result.route.final.tier == 3 and result.route.final.status == "supported"


def test_formal_significance_is_not_inferred_from_robustness_checks():
    case = next(case for case in claim_cases() if case.id == "customer_count")
    query = case.query()
    text = "There are 240 customers, statistically significant."
    claim = bind_extraction(
        text, annotation(text, [(text, "numeric", [number("240", [(0, 0)], "count")])]), query
    )[0]
    result = asyncio.run(TierRouter(Approver()).verify(claim, query, DATASET, assessment(query)))
    assert result.route.reason == "significance_not_established"
    assert result.route.final.status == "unverifiable"


def test_route_contract_rejects_overridden_mechanical_contradictions():
    claim, query = bound("money_drift")
    route = asyncio.run(TierRouter(None).verify(claim, query, DATASET, assessment(query))).route
    data = route.model_dump()
    data["final"] = {
        "claim_id": claim.id,
        "tier": 2,
        "status": "supported",
        "confidence": 1.0,
        "reason": "Forged override",
        "evidence_refs": [{"query_id": query.id}],
    }
    with pytest.raises(ValidationError):
        type(route).model_validate(data)


def test_causal_policy_does_not_run_an_explicit_statistical_plan():
    claim, query = bound("causal")
    runner = Runner(query, 100)
    result = asyncio.run(
        TierRouter(Approver(), runner, lambda *_: ["plan"]).verify(
            claim, query, DATASET, assessment(query)
        )
    )
    assert runner.calls == 0 and result.route.reason == "causal_policy"


def test_rewording_a_mean_cannot_bypass_required_statistical_evidence():
    query = QueryRecord(
        run_id=uuid4(),
        role="primary",
        sql="SELECT AVG(10) AS value",
        result_columns=["value"],
        result_rows=[[10]],
        row_count=1,
        runtime_ms=0,
    )
    text = "The value is 10."
    claim = bind_extraction(
        text, annotation(text, [(text, "numeric", [number("10", [(0, 0)])])]), query
    )[0]
    result = asyncio.run(TierRouter(Approver()).verify(claim, query, DATASET, assessment(query)))
    assert result.route.mechanical.status == "supported"
    assert result.route.statistical_state == "missing_plan"
    assert result.route.final.status == "unverifiable"
