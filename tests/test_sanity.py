"""Explicit units and population bounds, without classifying money as a count."""

from uuid import uuid4

import pytest

from app.models import QueryRecord
from app.verify.models import ResultRule
from app.verify.sanity import check_result


def result(value):
    return QueryRecord(
        run_id=uuid4(),
        role="primary",
        sql="SELECT 1",
        result_columns=["metric"],
        result_rows=[[value]],
        row_count=1,
        runtime_ms=1,
    )


@pytest.mark.parametrize(
    "value,kind,code",
    [
        (-1, "count", "invalid_count"),
        ("1.25", "count", "invalid_count"),
        ("100.01", "percent", "invalid_percent"),
        (-0.1, "percent", "invalid_percent"),
        (None, "number", "null_metric"),
        ("not numeric", "number", "nonnumeric_metric"),
    ],
)
def test_impossible_values_require_the_declared_units(value, kind, code):
    findings = check_result(result(value), (ResultRule(column=0, kind=kind),))
    assert code in {finding.code for finding in findings}


def test_population_bound_and_negative_balance_semantics():
    assert (
        check_result(result(241), (ResultRule(column=0, kind="count", upper_bound=240),))[0].code
        == "above_population"
    )
    assert check_result(result(-8019), (ResultRule(column=0, kind="number"),)) == []
    assert check_result(result(0), (ResultRule(column=0, kind="percent"),)) == []


def test_missing_units_are_not_guessed_from_a_column_name():
    assert check_result(result(-10)) == []


def test_empty_capped_and_failed_results_raise_review_signals():
    empty = QueryRecord(
        run_id=uuid4(),
        role="primary",
        sql="SELECT 1",
        result_columns=["v"],
        result_rows=[],
        row_count=0,
        runtime_ms=1,
    )
    assert check_result(empty)[0].code == "empty_result"
    capped = QueryRecord(**(result(1).model_dump() | {"truncated": True, "row_count": 2}))
    assert check_result(capped)[0].code == "truncated_result"
    failed = QueryRecord(
        run_id=uuid4(),
        role="primary",
        sql="SELECT 1",
        row_count=0,
        runtime_ms=1,
        error="query_timeout",
    )
    assert check_result(failed)[0].code == "execution_error"
