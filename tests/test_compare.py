"""Exact decimal semantics, tolerance, duplicate multiplicity, and abstention."""

from decimal import Decimal
from uuid import uuid4

import pytest

from app.models import QueryRecord
from app.verify.compare import compare_results
from app.verify.models import ComparisonOptions


def query(rows, *, truncated=False, error=None):
    width = len(rows[0]) if rows else 1
    return QueryRecord(
        run_id=uuid4(),
        role="primary",
        sql="SELECT 1",
        result_columns=[] if error else [f"c{i}" for i in range(width)],
        result_rows=rows,
        row_count=len(rows) + int(truncated),
        runtime_ms=1,
        truncated=truncated,
        error=error,
    )


def test_decimal_strings_and_numeric_values_compare_only_when_declared():
    a, b = query([["001"]]), query([[1]])
    assert compare_results(a, b).status == "disagreed"
    assert compare_results(a, b, ComparisonOptions(exact_numeric_columns=(0,))).status == "agreed"
    assert compare_results(query([["001"]]), query([["1"]])).status == "disagreed"


def test_large_exact_money_and_counts_do_not_round_through_float():
    options = ComparisonOptions(exact_numeric_columns=(0,))
    assert (
        compare_results(
            query([["9007199254740993"]]), query([["9007199254740992"]]), options
        ).status
        == "disagreed"
    )
    assert (
        compare_results(
            query([["1.000000000000000001"]]), query([["1.000000000000000002"]]), options
        ).status
        == "disagreed"
    )


def test_numeric_tolerance_and_non_greedy_duplicate_matching():
    options = ComparisonOptions(
        numeric_columns=(0,), absolute_tolerance=Decimal("0.6"), relative_tolerance=0
    )
    # First row can match either right row; the second can match only the first.
    assert compare_results(query([[1], [0]]), query([[0.5], [1.5]]), options).status == "agreed"
    assert compare_results(query([[1], [1]]), query([[1], [2]]), options).status == "disagreed"


def test_unordered_multisets_preserve_duplicates_and_labels():
    assert (
        compare_results(
            query([["A", 1], ["B", 2], ["A", 1]]), query([["A", 1], ["A", 1], ["B", 2]])
        ).status
        == "agreed"
    )
    assert (
        compare_results(query([["A", 1], ["A", 1]]), query([["A", 1], ["B", 1]])).status
        == "disagreed"
    )
    assert (
        compare_results(
            query([[True]]), query([[1]]), ComparisonOptions(numeric_columns=(0,))
        ).status
        == "inconclusive"
    )


def test_order_is_checked_only_when_requested():
    a, b = query([[1], [2]]), query([[2], [1]])
    assert compare_results(a, b).status == "agreed"
    assert compare_results(a, b, ComparisonOptions(ordered=True)).status == "disagreed"


@pytest.mark.parametrize(
    "left,right",
    [
        (query([]), query([])),
        (query([[1]], truncated=True), query([[1]])),
        (query([], error="query_failed"), query([[1]])),
    ],
)
def test_missing_or_capped_results_are_inconclusive(left, right):
    assert compare_results(left, right).status == "inconclusive"


def test_missing_numeric_contract_columns_or_bad_numeric_cells_are_inconclusive():
    assert (
        compare_results(query([[1]]), query([[1]]), ComparisonOptions(numeric_columns=(3,))).status
        == "inconclusive"
    )
    assert (
        compare_results(
            query([["not numeric"]]), query([[1]]), ComparisonOptions(numeric_columns=(0,))
        ).status
        == "inconclusive"
    )
