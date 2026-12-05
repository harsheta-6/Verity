from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.models import QueryRecord
from app.verify.statistical import (
    check_comparability,
    check_outlier_sensitivity,
    check_sample_sizes,
)
from app.verify.statistical_models import (
    OutlierRule,
    PeriodContext,
    SampleSizeRule,
    StatisticalAssessment,
)


def query(rows, columns=("value",), *, run_id=None, sql="SELECT 1"):
    return QueryRecord(
        run_id=run_id or uuid4(),
        role="primary",
        sql=sql,
        result_columns=list(columns),
        result_rows=rows,
        row_count=len(rows),
        runtime_ms=0,
    )


def period(start="2025-05-01T00:00:00Z", end="2025-06-01T00:00:00Z", **overrides):
    return PeriodContext(
        **(
            {
                "start": start,
                "end": end,
                "population_columns": (0,),
                "population_definition": "distinct completed-order customers",
                "metric_unit": "usd_cents",
            }
            | overrides
        )
    )


def codes(result):
    return {finding.code for finding in result.findings}


@pytest.mark.parametrize(
    "count,decision", [(0, "flagged"), (29, "flagged"), (30, "pass"), (300, "pass")]
)
def test_small_group_threshold_is_explicit_and_inclusive_at_minimum(count, decision):
    evidence = query([["West", str(count)]], ["region", "n"])
    result = check_sample_sizes(evidence, SampleSizeRule(count_column=1, group_columns=(0,)))
    assert result.decision == decision
    assert result.sample_groups[0].count == count
    if decision == "flagged":
        reference = result.findings[0].evidence_refs[-1]
        assert reference.query_id == evidence.id
        assert reference.cell.row_index == 0 and reference.cell.column_index == 1


def test_grouped_counts_are_not_the_number_of_returned_rows():
    result = check_sample_sizes(
        query([["a", 500], ["b", 7]], ["group", "n"]),
        SampleSizeRule(count_column=1, group_columns=(0,), minimum=10),
    )
    assert result.decision == "flagged"
    assert [(group.group, group.below_minimum) for group in result.sample_groups] == [
        (["a"], False),
        (["b"], True),
    ]


@pytest.mark.parametrize("count", [None, "bad", "NaN", "Infinity", -1, "2.5", True, "1e100000"])
def test_invalid_counts_cannot_pass(count):
    result = check_sample_sizes(query([[count]]), SampleSizeRule(count_column=0))
    assert result.decision == "inconclusive" and not result.complete
    assert codes(result) == {"invalid_sample_count"}


def test_duplicate_group_counts_do_not_silently_get_added():
    result = check_sample_sizes(query([[40], [40]]), SampleSizeRule(count_column=0))
    assert result.decision == "inconclusive"
    assert "duplicate_groups" in codes(result)


def test_healthy_constant_series_is_stable_and_does_not_modify_inputs():
    evidence = query([["100.00"] for _ in range(200)])
    before = evidence.model_dump_json()
    result = check_outlier_sensitivity(evidence, OutlierRule(value_column=0, reference_value=50))
    assert result.decision == "pass" and result.complete
    group = result.outlier_groups[0]
    assert group.full_mean == group.trimmed_mean == 100
    assert group.relative_change == 0 and group.reference_crossed is False
    assert group.removed_rows == [198, 199]
    assert evidence.model_dump_json() == before


def test_removing_top_one_percent_can_reverse_the_mean_against_a_reference():
    evidence = query([[1] for _ in range(99)] + [[10001]])
    result = check_outlier_sensitivity(evidence, OutlierRule(value_column=0, reference_value=50))
    group = result.outlier_groups[0]
    assert group.full_mean == 101 and group.trimmed_mean == 1
    assert group.reference_crossed is True and group.removed_rows == [99]
    assert result.decision == "flagged"
    assert codes(result) == {"outlier_reference_crossed", "outlier_mean_shift"}


def test_top_fraction_is_rounded_down_and_only_the_upper_tail_is_removed():
    result = check_outlier_sensitivity(
        query([[-10] for _ in range(148)] + [[-5]]), OutlierRule(value_column=0)
    )
    group = result.outlier_groups[0]
    assert len(group.removed_rows) == 1 and group.removed_rows == [148]
    assert group.trimmed_mean == -10


@pytest.mark.parametrize("size", [1, 30, 99])
def test_small_series_abstains_instead_of_claiming_one_percent_was_removed(size):
    result = check_outlier_sensitivity(
        query([[2] for _ in range(size)]), OutlierRule(value_column=0)
    )
    assert result.decision == "inconclusive"
    assert result.outlier_groups[0].trimmed_mean is None
    assert codes(result) == {"insufficient_for_trim"}


def test_zero_mean_does_not_divide_by_zero_or_hide_sensitivity():
    result = check_outlier_sensitivity(
        query([[-1] for _ in range(99)] + [[99]]), OutlierRule(value_column=0, reference_value=0)
    )
    group = result.outlier_groups[0]
    assert group.full_mean == 0 and group.trimmed_mean == -1
    assert group.relative_change is None and group.reference_crossed
    assert result.decision == "flagged"


def test_zero_constant_series_is_stable():
    result = check_outlier_sensitivity(
        query([[0] for _ in range(100)]), OutlierRule(value_column=0)
    )
    assert result.decision == "pass"
    assert result.outlier_groups[0].relative_change is None


def test_decimal_means_keep_precision_beyond_float_resolution():
    base, high = "1.000000000000000001", "1.000000000000000101"
    result = check_outlier_sensitivity(
        query([[base] for _ in range(99)] + [[high]]), OutlierRule(value_column=0)
    )
    group = result.outlier_groups[0]
    assert group.full_mean == Decimal("1.000000000000000002")
    assert group.trimmed_mean == Decimal(base)


@pytest.mark.parametrize("value", [None, True, "invalid", "NaN", "Infinity"])
def test_invalid_observations_are_not_silently_dropped(value):
    result = check_outlier_sensitivity(
        query([[1] for _ in range(99)] + [[value]]), OutlierRule(value_column=0)
    )
    assert result.decision == "inconclusive"
    assert codes(result) == {"invalid_observation"}
    assert result.outlier_groups == []


def test_each_outlier_group_is_checked_separately_and_partial_results_are_visible():
    rows = [["large", 10] for _ in range(100)] + [["small", 10] for _ in range(20)]
    result = check_outlier_sensitivity(
        query(rows, ["group", "value"]), OutlierRule(value_column=1, group_columns=(0,))
    )
    assert result.decision == "inconclusive" and not result.complete
    assert [group.count for group in result.outlier_groups] == [100, 20]


def test_configurable_sensitivity_threshold_and_absent_reference():
    evidence = query([[1] for _ in range(99)] + [[101]])
    strict = check_outlier_sensitivity(
        evidence, OutlierRule(value_column=0, relative_change_threshold="0.1")
    )
    loose = check_outlier_sensitivity(
        evidence, OutlierRule(value_column=0, relative_change_threshold="0.6")
    )
    assert strict.decision == "flagged" and loose.decision == "pass"
    assert strict.outlier_groups[0].reference_crossed is None


def test_extreme_decimal_ranges_abstain_safely():
    result = check_outlier_sensitivity(
        query([["1e10000"] for _ in range(99)] + [["1e-10000"]]), OutlierRule(value_column=0)
    )
    assert result.decision == "inconclusive"
    assert codes(result) == {"numeric_range_unavailable"}


def comparable_pair(left_rows=None, right_rows=None, left_period=None, right_period=None):
    left = query(left_rows if left_rows is not None else [[1], [2], [2]])
    right = query(right_rows if right_rows is not None else [[2], [1]], run_id=left.run_id)
    return check_comparability(
        left,
        right,
        left_period or period(),
        right_period or period("2025-07-01T00:00:00Z", "2025-08-01T00:00:00Z"),
    )


def test_population_equality_uses_members_not_order_or_duplicate_observations():
    result = comparable_pair()
    assert result.decision == "pass"
    assert result.population.left_members == result.population.right_members == 2
    assert result.population.common_members == 2
    assert result.population.left_only_members == result.population.right_only_members == 0


def test_equal_population_counts_do_not_hide_changed_members():
    result = comparable_pair([[1], [2]], [[2], [3]])
    assert result.decision == "flagged"
    assert result.population.common_members == 1
    assert result.population.left_only_members == result.population.right_only_members == 1
    assert codes(result) == {"different_population_members"}


def test_population_identity_preserves_types_and_leading_zeroes():
    assert "different_population_members" in codes(comparable_pair([[1]], [["1"]]))
    assert "different_population_members" in codes(comparable_pair([["001"]], [["1"]]))


def test_composite_population_keys_do_not_collapse_tenants():
    left = query([["a", 1], ["b", 1]], ["tenant", "id"])
    right = query([["a", 1], ["c", 1]], ["tenant", "id"], run_id=left.run_id)
    result = check_comparability(
        left, right, period(population_columns=(0, 1)), period(population_columns=(0, 1))
    )
    assert result.population.common_members == 1
    assert result.decision == "flagged"


@pytest.mark.parametrize("value", [None, True, "", " ", 1.0])
def test_missing_population_identity_abstains(value):
    result = comparable_pair([[value]], [[1]])
    assert result.decision == "inconclusive"
    assert codes(result) == {"missing_population_identity"}


def test_months_of_different_lengths_are_not_treated_as_equal_elapsed_windows():
    result = comparable_pair(right_period=period("2025-06-01T00:00:00Z", "2025-07-01T00:00:00Z"))
    assert result.decision == "flagged"
    assert codes(result) == {"unequal_period_lengths"}


def test_periods_compare_utc_instants_rather_than_local_clock_differences():
    eastern = timezone(timedelta(hours=-5))
    daylight = timezone(timedelta(hours=-4))
    start = datetime(2025, 3, 8, tzinfo=eastern)
    end = datetime(2025, 3, 10, tzinfo=daylight)
    result = comparable_pair(
        left_period=period(start, end),
        right_period=period(datetime(2025, 4, 1, tzinfo=UTC), datetime(2025, 4, 3, tzinfo=UTC)),
    )
    assert result.population.left_duration_microseconds == 47 * 3600 * 1000000
    assert result.population.right_duration_microseconds == 48 * 3600 * 1000000
    assert "unequal_period_lengths" in codes(result)


def test_explicit_different_units_and_population_definitions_warn_even_with_equal_members():
    result = comparable_pair(
        right_period=period(metric_unit="eur", population_definition="all customers")
    )
    assert codes(result) == {"different_metric_units", "different_population_definitions"}


@pytest.mark.parametrize("state", ["empty", "failed", "capped", "limit", "offset", "bad_sql"])
def test_all_checks_abstain_on_unavailable_or_hidden_partial_evidence(state):
    evidence = query([[40] for _ in range(100)])
    if state == "empty":
        evidence = query([])
    elif state == "failed":
        evidence = QueryRecord(
            run_id=evidence.run_id,
            role="primary",
            sql="SELECT 1",
            row_count=0,
            runtime_ms=0,
            error="query_timeout",
        )
    elif state == "capped":
        evidence = evidence.model_copy(update={"truncated": True, "row_count": 101})
    else:
        evidence.sql = {
            "limit": "SELECT 1 LIMIT 100",
            "offset": "SELECT 1 OFFSET 1",
            "bad_sql": "SELECT (",
        }[state]
    other = query([[1]], run_id=evidence.run_id)
    results = [
        check_sample_sizes(evidence, SampleSizeRule(count_column=0)),
        check_outlier_sensitivity(evidence, OutlierRule(value_column=0)),
        check_comparability(evidence, other, period(), period()),
    ]
    assert all(result.decision == "inconclusive" and not result.complete for result in results)


def test_comparability_rejects_cross_run_or_reused_query_evidence():
    left, right = query([[1]]), query([[1]])
    assert codes(check_comparability(left, right, period(), period())) == {"different_runs"}
    assert codes(check_comparability(left, left, period(), period())) == {"same_evidence"}


def test_invalid_columns_abstain():
    evidence = query([[1]])
    assert check_sample_sizes(evidence, SampleSizeRule(count_column=1)).decision == "inconclusive"
    assert (
        check_outlier_sensitivity(evidence, OutlierRule(value_column=1)).decision == "inconclusive"
    )
    other = query([[1]], run_id=evidence.run_id)
    assert (
        check_comparability(evidence, other, period(population_columns=(1,)), period()).decision
        == "inconclusive"
    )


@pytest.mark.parametrize(
    "factory,fields",
    [
        (SampleSizeRule, {"count_column": -1}),
        (SampleSizeRule, {"count_column": 0, "minimum": 0}),
        (SampleSizeRule, {"count_column": 0, "group_columns": (0,)}),
        (OutlierRule, {"value_column": 0, "group_columns": (1, 1)}),
        (OutlierRule, {"value_column": 0, "reference_value": "NaN"}),
        (OutlierRule, {"value_column": 0, "relative_change_threshold": 0}),
    ],
)
def test_invalid_rules_are_rejected(factory, fields):
    with pytest.raises(ValidationError):
        factory(**fields)


@pytest.mark.parametrize(
    "fields",
    [
        {"end": "2025-04-01T00:00:00Z"},
        {"start": "2025-05-01"},
        {"population_columns": ()},
        {"population_columns": (0, 0)},
    ],
)
def test_invalid_period_context_is_rejected(fields):
    with pytest.raises(ValidationError):
        period(**fields)


def test_statistical_results_round_trip_without_becoming_claim_verdicts():
    results = [
        check_sample_sizes(query([[10]]), SampleSizeRule(count_column=0)),
        check_outlier_sensitivity(query([[1] for _ in range(100)]), OutlierRule(value_column=0)),
        comparable_pair(),
    ]
    for result in results:
        assert result.tier == 2 and result.verification_scope == "statistical_risk_only"
        assert StatisticalAssessment.model_validate_json(result.model_dump_json()) == result
        assert "claim_id" not in result.model_dump()
