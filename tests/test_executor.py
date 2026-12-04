"""The SQL guard runs before any connection and result normalization is exact."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import SecretStr

from app.datasets import get_dataset
from app.sandbox.executor import ResultLimitError, SandboxedExecutor, normalize_cell
from bench.check_phase2 import REJECTED_SQL


@pytest.mark.parametrize("sql", list(REJECTED_SQL.values()), ids=list(REJECTED_SQL))
def test_rejected_sql_never_opens_a_database_connection(monkeypatch, sql):
    monkeypatch.setattr(
        "app.sandbox.executor.psycopg.connect",
        lambda *a, **kw: pytest.fail("Unsafe SQL reached the connection layer"),
    )
    result = SandboxedExecutor(SecretStr("not-a-real-connection")).execute(
        sql, get_dataset("synthetic_ecommerce"), uuid4()
    )
    assert result.error.startswith("sql_rejected:")
    assert result.executed_sql is None
    assert result.result_rows == []
    assert result.row_count == 0


def test_decimal_and_datetime_precision_survive_normalization():
    assert normalize_cell(Decimal("1000000.000000000000000001")) == "1000000.000000000000000001"
    assert normalize_cell(datetime(2025, 1, 1, tzinfo=UTC)) == "2025-01-01T00:00:00+00:00"
    assert normalize_cell({"b": 2, "a": "value"}) == '{"a":"value","b":2}'
    for cell in [None, True, 12, 1.5, "text"]:
        assert type(normalize_cell(cell)) is type(cell)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), Decimal("NaN"), object()])
def test_nonfinite_or_unsupported_values_are_rejected(value):
    with pytest.raises(ResultLimitError):
        normalize_cell(value)


@pytest.mark.parametrize(
    "options",
    [
        {"row_limit": 0},
        {"row_limit": 1001},
        {"row_limit": True},
        {"timeout_ms": 0},
        {"timeout_ms": 3001},
        {"timeout_ms": True},
    ],
)
def test_executor_limits_cannot_exceed_the_hard_bounds(options):
    with pytest.raises(ValueError):
        SandboxedExecutor(SecretStr("unused"), **options)
