"""Fail-closed SQL policy, including cases beyond a SELECT-prefix check."""

import pytest
from sqlglot import parse_one

from app.datasets import get_dataset
from app.sandbox.guard import SqlRejected, validate_sql
from bench.check_phase2 import REJECTED_SQL
from bench.phase2_cases import CASES

SYNTHETIC = get_dataset("synthetic_ecommerce")


@pytest.mark.parametrize("case", CASES, ids=lambda case: case.id)
def test_all_ten_fixture_queries_are_valid_and_scoped(case):
    sql = validate_sql(case.sql, get_dataset(case.dataset))
    assert get_dataset(case.dataset).schema in sql
    assert parse_one(sql, read="postgres") is not None


@pytest.mark.parametrize("sql", list(REJECTED_SQL.values()), ids=list(REJECTED_SQL))
def test_unsafe_queries_are_rejected(sql):
    with pytest.raises(SqlRejected):
        validate_sql(sql, SYNTHETIC)


@pytest.mark.parametrize(
    "sql",
    [
        "",
        "-- only a comment",
        "SELECT 1; SELECT 2",
        "SELECT 1;;",
        "SELECT pg_sleep(2)",
        "SELECT pg_notify('channel','message')",
        "SELECT pg_advisory_lock(1)",
        "SELECT nextval('a_sequence')",
        "SELECT * FROM generate_series(1,1000000)",
        "SELECT pg_catalog.sum(id) FROM orders",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM public.orders",
        "SELECT * FROM another_database.analytics_synthetic.orders",
        "SELECT CAST('orders' AS regclass)",
        "EXPLAIN SELECT * FROM orders",
        "COPY orders TO STDOUT",
        "SHOW statement_timeout",
        "DO 'BEGIN END'",
        "SELECT * FROM orders UNION SELECT * FROM orders",
        "SELECT UPPER('abc') INTO x",
        "SELECT * FROM orders WHERE id IN (SELECT id FROM verity.runs)",
        "WITH x AS (SELECT * FROM analytics_public.contacts) SELECT * FROM x",
    ],
)
def test_additional_commands_side_effects_or_unsupported_constructs_fail_closed(sql):
    with pytest.raises(SqlRejected):
        validate_sql(sql, SYNTHETIC)


def test_ctes_shadowing_table_names_do_not_escape_the_dataset():
    sql = validate_sql("WITH orders AS (SELECT id FROM customers) SELECT * FROM orders", SYNTHETIC)
    assert "analytics_synthetic.customers" in sql
    assert "FROM orders" in sql
    assert "analytics_synthetic.orders" not in sql


def test_case_folding_and_quoted_identifiers_match_postgres_rules():
    assert "analytics_synthetic.orders" in validate_sql("SELECT ID FROM ORDERS", SYNTHETIC)
    assert 'analytics_synthetic."orders"' in validate_sql('SELECT * FROM "orders"', SYNTHETIC)
    with pytest.raises(SqlRejected):
        validate_sql('SELECT * FROM "ORDERS"', SYNTHETIC)


def test_comments_and_semicolons_inside_literals_are_data():
    sql = validate_sql("SELECT '; DROP TABLE x' AS message /* private comment */", SYNTHETIC)
    assert "private comment" not in sql
    assert "'; DROP TABLE x'" in sql


def test_unknown_dataset_and_excessive_sql_are_rejected():
    with pytest.raises(ValueError):
        get_dataset("other")
    with pytest.raises(SqlRejected):
        validate_sql("SELECT '" + "x" * 20_000 + "'", SYNTHETIC)
