from decimal import Decimal
from uuid import uuid4

import pytest

from app.config import Settings
from app.datasets import get_dataset
from app.sandbox.executor import SandboxedExecutor
from app.verify.statistical import (
    check_comparability,
    check_outlier_sensitivity,
    check_sample_sizes,
)
from app.verify.statistical_models import OutlierRule, PeriodContext, SampleSizeRule

pytestmark = pytest.mark.postgres
SYNTHETIC = get_dataset("synthetic_ecommerce")
MAY = (
    "status='completed' AND ordered_at >= '2025-05-01T00:00:00Z' "
    "AND ordered_at < '2025-06-01T00:00:00Z'"
)
JUNE = (
    "status='completed' AND ordered_at >= '2025-06-01T00:00:00Z' "
    "AND ordered_at < '2025-07-01T00:00:00Z'"
)


@pytest.fixture(scope="module")
def executor(request):
    if not request.config.getoption("--postgres"):
        pytest.skip("Use --postgres for statistical-check integration")
    return SandboxedExecutor(Settings().analytics_database_url)


def window(start, end, *, definition="completed-order customers"):
    return PeriodContext(
        start=start,
        end=end,
        population_columns=(0,),
        population_definition=definition,
        metric_unit="usd_cents",
    )


def test_real_group_counts_warn_for_small_catalogue_groups_and_accept_large_order_groups(executor):
    small = executor.execute(
        "SELECT category, COUNT(*) FROM products GROUP BY category", SYNTHETIC, uuid4()
    )
    small_result = check_sample_sizes(small, SampleSizeRule(count_column=1, group_columns=(0,)))
    assert small.error is None and small_result.decision == "flagged"
    assert all(group.below_minimum for group in small_result.sample_groups)
    large = executor.execute(
        f"SELECT region_id, COUNT(*) FROM orders WHERE {MAY} GROUP BY region_id",
        SYNTHETIC,
        uuid4(),
    )
    large_result = check_sample_sizes(large, SampleSizeRule(count_column=1, group_columns=(0,)))
    assert large.error is None and large_result.decision == "pass"
    assert [group.count for group in large_result.sample_groups] == [80] * 4


def test_trimmed_means_match_independent_postgresql_window_aggregation(executor):
    run_id = uuid4()
    evidence = executor.execute(
        f"SELECT id, total_cents FROM orders WHERE {MAY} ORDER BY id",
        SYNTHETIC,
        run_id,
    )
    assert evidence.error is None and not evidence.truncated
    result = check_outlier_sensitivity(evidence, OutlierRule(value_column=1, reference_value=0))
    group = result.outlier_groups[0]
    assert group.count == 320 and len(group.removed_rows) == 3
    assert result.complete and group.reference_crossed is False
    independent = executor.execute(
        "WITH ranked AS (SELECT total_cents, "
        "ROW_NUMBER() OVER(ORDER BY total_cents DESC, id DESC) AS rank, "
        f"COUNT(*) OVER() AS n FROM orders WHERE {MAY}) "
        "SELECT AVG(CAST(total_cents AS NUMERIC(38,20))), "
        "AVG(CAST(total_cents AS NUMERIC(38,20))) FILTER(WHERE rank > n/100) FROM ranked",
        SYNTHETIC,
        run_id,
    )
    assert independent.error is None
    original, trimmed = map(Decimal, independent.result_rows[0])
    assert abs(group.full_mean - original) < Decimal("1e-18")
    assert abs(group.trimmed_mean - trimmed) < Decimal("1e-18")


def test_real_months_warn_for_unequal_lengths_and_changing_active_populations(executor):
    run_id = uuid4()
    left = executor.execute(
        f"SELECT DISTINCT customer_id FROM orders WHERE {MAY}", SYNTHETIC, run_id
    )
    right = executor.execute(
        f"SELECT DISTINCT customer_id FROM orders WHERE {JUNE}", SYNTHETIC, run_id
    )
    result = check_comparability(
        left,
        right,
        window("2025-05-01T00:00:00Z", "2025-06-01T00:00:00Z"),
        window("2025-06-01T00:00:00Z", "2025-07-01T00:00:00Z"),
    )
    assert result.decision == "flagged" and result.complete
    assert {finding.code for finding in result.findings} == {
        "unequal_period_lengths",
        "different_population_members",
    }
    assert result.population.left_members == len(left.result_rows)
    assert result.population.right_members == len(right.result_rows)
    assert result.population.left_only_members > 0


def test_equal_elapsed_windows_and_same_eligible_population_are_comparable(executor):
    run_id = uuid4()
    left = executor.execute("SELECT id FROM customers ORDER BY id", SYNTHETIC, run_id)
    right = executor.execute("SELECT id FROM customers ORDER BY id DESC", SYNTHETIC, run_id)
    result = check_comparability(
        left,
        right,
        window("2025-05-01T00:00:00Z", "2025-06-01T00:00:00Z", definition="all eligible customers"),
        window("2025-07-01T00:00:00Z", "2025-08-01T00:00:00Z", definition="all eligible customers"),
    )
    assert result.decision == "pass"
    assert result.population.common_members == 240


def test_executor_cap_on_public_observations_is_never_treated_as_complete(executor):
    evidence = executor.execute(
        "SELECT balance_eur FROM contacts", get_dataset("uci_bank_marketing"), uuid4()
    )
    assert evidence.error is None and evidence.truncated
    result = check_outlier_sensitivity(evidence, OutlierRule(value_column=0))
    assert result.decision == "inconclusive"
    assert {finding.code for finding in result.findings} == {"truncated_evidence"}
