"""Schema-grain, null and timestamp lint rules on known-bad and safe queries."""

import pytest

from app.schema import ColumnSchema, SchemaDescription, TableSchema
from app.verify.lint import lint_sql


@pytest.fixture
def schema():
    def table(name, columns):
        return TableSchema(
            name=name,
            primary_key=["id"],
            columns=[
                ColumnSchema(
                    name=column,
                    data_type="timestamp with time zone" if column == "ordered_at" else "bigint",
                    nullable=column == "discount_cents",
                )
                for column in columns
            ],
        )

    return SchemaDescription(
        dataset="synthetic_ecommerce",
        schema_name="analytics_synthetic",
        definitions="Fixture schema",
        tables=[
            table("orders", ["id", "customer_id", "region_id", "total_cents", "ordered_at"]),
            table(
                "order_items",
                ["id", "order_id", "product_id", "line_total_cents", "discount_cents"],
            ),
            table("customers", ["id"]),
            table("regions", ["id"]),
            table("refunds", ["id", "order_id"]),
        ],
    )


@pytest.mark.parametrize(
    "sql,code",
    [
        (
            "SELECT SUM(o.total_cents) FROM orders o JOIN order_items i ON i.order_id=o.id",
            "join_fanout",
        ),
        (
            "SELECT AVG(o.total_cents) FROM orders o JOIN order_items i ON i.order_id=o.id",
            "join_fanout",
        ),
        (
            "SELECT COUNT(o.id) FROM orders o JOIN order_items i ON i.order_id=o.id",
            "missing_distinct",
        ),
        (
            "SELECT SUM(i.line_total_cents) FROM orders o JOIN order_items i ON i.order_id=o.id "
            "JOIN refunds r ON r.order_id=o.id",
            "join_fanout",
        ),
        ("SELECT SUM(discount_cents) FROM order_items", "nullable_aggregate"),
        ("SELECT AVG(i.discount_cents) FROM order_items i", "nullable_aggregate"),
        ("SELECT COUNT(*) FROM orders WHERE ordered_at >= '2025-05-01'", "date_bounds"),
        (
            "SELECT COUNT(*) FROM orders WHERE ordered_at BETWEEN '2025-05-01' AND '2025-06-01'",
            "date_bounds",
        ),
        (
            "SELECT COUNT(*) FROM orders WHERE ordered_at >= '2025-05-01' "
            "OR ordered_at < '2025-06-01'",
            "date_bounds",
        ),
    ],
)
def test_known_bad_queries_raise_the_targeted_rule(schema, sql, code):
    assert code in {finding.code for finding in lint_sql(sql, schema)}


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(i.line_total_cents) FROM orders o JOIN order_items i ON i.order_id=o.id",
        "SELECT SUM(o.total_cents) FROM orders o JOIN regions r ON r.id=o.region_id",
        "SELECT COUNT(DISTINCT o.id) FROM orders o JOIN order_items i ON i.order_id=o.id",
        "SELECT SUM(COALESCE(discount_cents,0)) FROM order_items",
        "SELECT COALESCE(SUM(discount_cents),0) FROM order_items",
        "SELECT COUNT(*) FROM orders WHERE ordered_at >= '2025-05-01' "
        "AND ordered_at < '2025-06-01'",
        "SELECT SUM(o.total_cents) FROM orders o JOIN "
        "(SELECT order_id FROM order_items GROUP BY order_id) i ON i.order_id=o.id",
    ],
)
def test_safe_grains_and_explicit_null_date_policies_do_not_raise(schema, sql):
    assert lint_sql(sql, schema) == []


def test_lint_parse_failure_abstains_with_a_review_warning(schema):
    assert lint_sql("DROP TABLE orders", schema)[0].code == "sql_lint_unavailable"
