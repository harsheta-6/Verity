"""Mechanical evidence and extraction contracts, using scripted provider outputs."""

import asyncio
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.agents.extractor import ClaimExtractor, ExtractionError, bind_extraction
from app.claims.text import mentions
from app.config import Settings
from app.models import ExtractedClaims, LabelAssertion, QueryRecord, TextSpan
from app.verify.models import ComparisonResult, Tier1Assessment
from app.verify.numeric import match_claim
from bench.claim_cases import annotation, claim_cases, demo_case, fixture_provider, number

CASES = claim_cases()


def assessment(query, decision="pass"):
    return Tier1Assessment(
        primary_query_id=query.id,
        decision=decision,
        comparison=ComparisonResult(status="agreed", reason="Scripted passing unit-test control"),
    )


def evaluate(
    text, sql, rows, bindings, *, kind="numeric", columns=None, dataset="synthetic_ecommerce"
):
    query = QueryRecord(
        run_id=uuid4(),
        role="primary",
        sql=sql,
        result_columns=columns or ["value"],
        result_rows=rows,
        row_count=len(rows),
        runtime_ms=0,
    )
    claims = bind_extraction(text, annotation(text, [(text, kind, bindings)]), query)
    return match_claim(claims[0], query, dataset, assessment(query))


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_twenty_hand_annotated_extractions_and_numeric_expectations(case):
    query = case.query()

    async def extract():
        async with fixture_provider(
            Settings(_env_file=None), extraction=case.extraction
        ) as provider:
            return await ClaimExtractor(provider).extract(case.paragraph, query)

    claims = asyncio.run(extract())
    assert len(claims) == len(case.extraction.claims)
    for claim, expected in zip(claims, case.extraction.claims, strict=True):
        assert claim.text == expected.text
        assert claim.type == expected.type
        assert claim.source_span == expected.source_span
        assert claim.assertions == expected.assertions
        assert claim.labels == expected.labels
        assert claim.linked_query == query.id
        assert claim.run_id == query.run_id
    verdicts = [match_claim(claim, query, case.dataset, assessment(query)) for claim in claims]
    assert tuple(verdict.status for verdict in verdicts) == case.expected


def test_coverage_rejects_silently_omitted_causal_statement():
    case, extraction = demo_case()
    partial = ExtractedClaims(claims=extraction.claims[:2])
    with pytest.raises(ExtractionError, match="omitted"):
        bind_extraction(
            case.narrative, partial, next(c for c in CASES if c.id == "comparison").query()
        )


def test_rephrased_extraction_and_bad_preview_references_are_rejected():
    case = CASES[0]
    changed = case.extraction.model_copy(deep=True)
    changed.claims[0].text = "Invented revenue statement."
    with pytest.raises(ExtractionError, match="verbatim"):
        bind_extraction(case.paragraph, changed, case.query())
    changed = case.extraction.model_copy(deep=True)
    changed.claims[0].assertions[0].cells[0].row_index = 50
    with pytest.raises(ExtractionError, match="preview"):
        bind_extraction(case.paragraph, changed, case.query())


@pytest.mark.parametrize("mutation", ["missing", "duplicate", "wrong_span"])
def test_all_numbers_need_exact_unique_bindings(mutation):
    case = CASES[0]
    query = case.query()
    claim = bind_extraction(case.paragraph, case.extraction, query)[0]
    if mutation == "missing":
        claim.assertions = []
    elif mutation == "duplicate":
        claim.assertions.append(claim.assertions[0])
    else:
        claim.assertions[0].span.end -= 1
    assert match_claim(claim, query, case.dataset, assessment(query)).status == "unverifiable"


@pytest.mark.parametrize(
    "text,values",
    [
        ("May 2025 revenue was $1.20.", [Decimal("1.20")]),
        ("2025-06-01: six refunds and 1.2 million dollars.", [Decimal(6), Decimal(1200000)]),
        ("Change: -25% and +12.5%.", [Decimal(-25), Decimal("12.5")]),
        ("Value: 1.000000000000000001.", [Decimal("1.000000000000000001")]),
    ],
)
def test_mentions_preserve_precision_and_skip_calendar_dates(text, values):
    assert [token.value for token in mentions(text)] == values


@pytest.mark.parametrize("decision", ["flagged", "inconclusive", None])
def test_matching_numbers_require_passing_query_checks(decision):
    case = CASES[0]
    query = case.query()
    claim = bind_extraction(case.paragraph, case.extraction, query)[0]
    checked = None if decision is None else assessment(query, decision)
    assert match_claim(claim, query, case.dataset, checked).status == "unverifiable"


def test_identical_value_elsewhere_does_not_rescue_wrong_citation():
    verdict = evaluate(
        "There are 240 customers.",
        "SELECT COUNT(*), COUNT(*) FROM customers",
        [[100, 240]],
        [number("240", [(0, 0)], "count")],
        columns=["a", "b"],
    )
    assert verdict.status == "contradicted"


@pytest.mark.parametrize("unit", ["number", "count"])
def test_counts_stay_exact_even_when_declared_unit_is_number(unit):
    verdict = evaluate(
        "There are 0.2 thousand customers.",
        "SELECT COUNT(*) FROM customers",
        [[240]],
        [number("0.2 thousand", [(0, 0)], unit)],
    )
    assert verdict.status == "contradicted"


def test_rounding_half_up_and_currency_conversion():
    assert (
        evaluate(
            "Revenue was $1.01.",
            "SELECT SUM(total_cents) FROM orders",
            [[101]],
            [number("$1.01", [(0, 0)], "usd")],
        ).status
        == "supported"
    )
    assert (
        evaluate("Value was 1.3.", "SELECT 1.25", [["1.25"]], [number("1.3", [(0, 0)])]).status
        == "supported"
    )
    assert (
        evaluate(
            "Balance was $100.",
            "SELECT AVG(balance_eur) FROM contacts",
            [[100]],
            [number("$100", [(0, 0)], "usd")],
            dataset="uci_bank_marketing",
        ).status
        == "unverifiable"
    )


def test_units_cannot_be_asserted_by_model_for_an_unknown_column():
    assert (
        evaluate(
            "Revenue was $100.", "SELECT id FROM orders", [[100]], [number("$100", [(0, 0)], "usd")]
        ).status
        == "unverifiable"
    )


def test_nonfinite_boolean_and_null_evidence_abstains():
    for value in ("NaN", "Infinity", True, None):
        assert (
            evaluate("Value was 1.", "SELECT 1", [[value]], [number("1", [(0, 0)])]).status
            == "unverifiable"
        )


def test_direct_trends_require_chronology_even_if_misclassified_numeric():
    assert (
        evaluate(
            "Revenue fell to $18,000.",
            "SELECT SUM(total_cents) FROM orders",
            [[1800000]],
            [number("$18,000", [(0, 0)], "usd")],
        ).status
        == "unverifiable"
    )
    case = next(case for case in CASES if case.id == "comparison")
    query = case.query()
    query.result_rows[0][0], query.result_rows[1][0] = "2025-06", "2025-05"
    claim = bind_extraction(case.paragraph, case.extraction, query)[0]
    assert match_claim(claim, query, case.dataset, assessment(query)).status == "unverifiable"


def test_change_difference_and_percentage_points():
    verdict = evaluate(
        "Revenue fell $6,000.",
        "SELECT month, SUM(total_cents) FROM orders",
        [["2025-05", 2400000], ["2025-06", 1800000]],
        [number("$6,000", [(0, 1), (1, 1)], "usd", "difference")],
        kind="trend",
        columns=["month", "revenue_cents"],
    )
    assert verdict.status == "supported"
    case = next(case for case in CASES if case.id == "percent_change")
    query = case.query()
    query.result_rows[0][0] = "unknown"
    claim = bind_extraction(case.paragraph, case.extraction, query)[0]
    assert match_claim(claim, query, case.dataset, assessment(query)).status == "unverifiable"


def test_query_identity_errors_and_caps_abstain():
    case = CASES[0]
    query = case.query()
    claim = bind_extraction(case.paragraph, case.extraction, query)[0]
    wrong = claim.model_copy(update={"linked_query": uuid4()})
    assert match_claim(wrong, query, case.dataset, assessment(query)).status == "unverifiable"
    query.truncated, query.row_count = True, 2
    assert match_claim(claim, query, case.dataset, assessment(query)).status == "unverifiable"


def test_operand_counts_and_empty_spans_are_rejected():
    data = CASES[0].extraction.model_dump()
    data["claims"][0]["assertions"][0]["operation"] = "percent_change"
    with pytest.raises(ValidationError):
        ExtractedClaims.model_validate(data)
    data = CASES[0].extraction.model_dump()
    data["claims"][0]["source_span"]["end"] = 0
    with pytest.raises(ValidationError):
        ExtractedClaims.model_validate(data)


def test_misleading_region_filter_under_or_does_not_establish_context():
    verdict = evaluate(
        "West revenue was 100 cents.",
        "SELECT SUM(o.total_cents) FROM orders o JOIN regions r ON r.id=o.region_id "
        "WHERE r.name='West' OR TRUE",
        [[100]],
        [number("100", [(0, 0)], "usd_cents")],
    )
    assert verdict.status == "unverifiable"


def test_incidental_hundred_literal_does_not_make_a_ratio_a_percentage():
    verdict = evaluate(
        "The value was 1%.",
        "SELECT COUNT(*) FILTER(WHERE balance_eur=100)/COUNT(*) FROM contacts",
        [[1]],
        [number("1%", [(0, 0)], "percent")],
        dataset="uci_bank_marketing",
    )
    assert verdict.status == "unverifiable"


def test_percentage_point_change_is_distinct_from_percent_change():
    verdict = evaluate(
        "The rate rose 2 percentage points.",
        "SELECT month, 100.0*COUNT(*) FILTER(WHERE subscribed)/COUNT(*) FROM contacts",
        [["2025-05", 10], ["2025-06", 12]],
        [number("2", [(0, 1), (1, 1)], "percentage_points", "difference")],
        columns=["month", "rate"],
        kind="trend",
        dataset="uci_bank_marketing",
    )
    assert verdict.status == "supported"


def test_explicit_label_mismatch_keeps_its_evidence_reference():
    case = next(case for case in CASES if case.id == "comparison")
    query = case.query()
    claim = bind_extraction(case.paragraph, case.extraction, query)[0]
    claim.labels = [
        LabelAssertion(span=TextSpan(start=0, end=4), cell={"row_index": 0, "column_index": 0})
    ]
    verdict = match_claim(claim, query, case.dataset, assessment(query))
    assert verdict.status == "contradicted"
    assert verdict.evidence_refs[0].cell == claim.labels[0].cell


def test_extractor_bounds_its_input_before_any_model_request():
    class NeverCalled:
        async def structured(self, *args, **kwargs):
            raise AssertionError("Oversized input reached provider")

    with pytest.raises(ExtractionError, match="12000"):
        asyncio.run(ClaimExtractor(NeverCalled()).extract("a" * 12001, CASES[0].query()))


def test_repeated_or_signed_currency_tokens_do_not_crash_parser():
    for text in ("--12", "-$-1", "$-1", "-€1", "€+1"):
        assert isinstance(mentions(text), list)
