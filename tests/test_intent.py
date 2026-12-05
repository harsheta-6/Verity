"""Question contracts derive requirements from wording, never expected values."""

from app.schema import ColumnSchema, SchemaDescription, TableSchema
from app.verify.intent import check_question_contract

SCHEMA = SchemaDescription(
    dataset="synthetic_ecommerce",
    schema_name="analytics_synthetic",
    definitions="Completed order metrics",
    tables=[
        TableSchema(
            name="orders",
            primary_key=["id"],
            columns=[
                ColumnSchema(
                    name="ordered_at", data_type="timestamp with time zone", nullable=False
                )
            ],
        )
    ],
)


def codes(question, sql):
    return {finding.code for finding in check_question_contract(question, sql, SCHEMA)}


def test_explicit_status_and_distinct_grain_requirements():
    assert "question_status_filter" in codes(
        "How many completed orders?", "SELECT COUNT(*) FROM orders"
    )
    assert not codes("How many all-status orders?", "SELECT COUNT(*) FROM orders")
    assert not codes("How many orders are not yet completed?", "SELECT COUNT(*) FROM orders")
    assert not codes("How many non-completed orders?", "SELECT COUNT(*) FROM orders")
    assert "question_customer_grain" in codes(
        "How many distinct customers?", "SELECT COUNT(customer_id) FROM orders"
    )
    assert not codes(
        "How many distinct customers?", "SELECT COUNT(DISTINCT customer_id) FROM orders"
    )


def test_named_month_windows_generalize_to_an_unseen_leap_year():
    question = "How many orders in UTC month 2032-02?"
    good = (
        "SELECT COUNT(*) FROM orders WHERE ordered_at >= '2032-02-01' AND ordered_at < '2032-03-01'"
    )
    assert not codes(question, good)
    assert not codes(question, good.upper())
    assert "question_period_mismatch" in codes(question, good.replace("2032-02-01", "2032-02-02"))
    assert "question_period_missing" in codes(question, "SELECT COUNT(*) FROM orders")
    assert not codes("How many orders on day 2032-02-20?", "SELECT COUNT(*) FROM orders")
    assert not codes(
        "Compare month 2032-02 against the previous month", "SELECT COUNT(*) FROM orders"
    )
