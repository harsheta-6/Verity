"""Independent SQL checks of planted signals and relational integrity.

SQLite runs the shared DDL and exported inserts locally. These tests do not
claim PostgreSQL loading, timestamp semantics, privileges, or role enforcement.
"""

import json
import random
import sqlite3
from datetime import datetime

import pytest

from bench.generate import generate, main, render_sql


@pytest.fixture(scope="module", params=[42, 7], ids=["default-seed", "alternate-seed"])
def database(request):
    connection = sqlite3.connect(":memory:")
    connection.executescript(render_sql(generate(request.param), dialect="sqlite"))
    yield connection
    connection.close()


def test_generator_is_byte_reproducible_and_does_not_use_global_random():
    before = random.getstate()
    first = render_sql(generate())
    assert first == render_sql(generate(42))
    assert first != render_sql(generate(7))
    assert before == random.getstate()


def test_schema_has_all_six_populated_tables_and_expected_order_counts(database):
    counts = {
        name: database.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0]
        for name in ("regions", "customers", "products", "orders", "order_items", "refunds")
    }
    assert counts["regions"] == 4
    assert counts["customers"] == 240
    assert counts["products"] == 16
    assert counts["orders"] == 1968
    assert counts["order_items"] > counts["orders"]
    assert counts["refunds"] == 261
    assert database.execute(
        "SELECT status, COUNT(*) FROM orders GROUP BY status ORDER BY status"
    ).fetchall() == [("cancelled", 24), ("completed", 1920), ("pending", 24)]
    assert database.execute("PRAGMA foreign_key_check").fetchall() == []


def test_all_six_monthly_revenue_targets_are_exact(database):
    assert database.execute("""
        SELECT SUBSTR(CAST(ordered_at AS TEXT), 1, 7), SUM(total_cents)
        FROM orders WHERE status = 'completed'
        GROUP BY 1 ORDER BY 1
    """).fetchall() == [
        ("2025-01", 8_200_000),
        ("2025-02", 8_610_000),
        ("2025-03", 9_020_000),
        ("2025-04", 9_430_000),
        ("2025-05", 9_840_000),
        ("2025-06", 9_550_000),
    ]


def test_west_has_exactly_a_25_percent_drop_from_may_to_june(database):
    rows = database.execute("""
        SELECT SUBSTR(CAST(o.ordered_at AS TEXT), 1, 7), SUM(o.total_cents)
        FROM orders o JOIN regions r ON r.id = o.region_id
        WHERE o.status = 'completed' AND r.name = 'West'
          AND o.ordered_at >= '2025-05-01' AND o.ordered_at < '2025-07-01'
        GROUP BY 1 ORDER BY 1
    """).fetchall()
    assert rows == [("2025-05", 2_400_000), ("2025-06", 1_800_000)]
    assert (rows[0][1] - rows[1][1]) * 100 == rows[0][1] * 25


def test_pricing_error_is_limited_to_eight_june_west_earbud_units(database):
    rows = database.execute("""
        SELECT p.sku, p.list_price_cents, i.unit_price_cents, r.name,
               SUBSTR(CAST(o.ordered_at AS TEXT), 1, 7), COUNT(*), SUM(i.quantity)
        FROM order_items i JOIN products p ON p.id = i.product_id
        JOIN orders o ON o.id = i.order_id JOIN regions r ON r.id = o.region_id
        WHERE i.unit_price_cents <> p.list_price_cents
        GROUP BY 1, 2, 3, 4, 5
    """).fetchall()
    assert rows == [("EARBUDS", 12900, 1290, "West", "2025-06", 8, 8)]


def test_customer_inactivity_is_75_percent_versus_10_percent_control(database):
    # Churn proxy: customers with a completed order in May, and none in June.
    rows = database.execute("""
        WITH may AS (
            SELECT DISTINCT c.id, c.cohort FROM customers c
            JOIN orders o ON o.customer_id = c.id
            WHERE o.status = 'completed'
              AND o.ordered_at >= '2025-05-01' AND o.ordered_at < '2025-06-01'
        ), june AS (
            SELECT DISTINCT customer_id FROM orders
            WHERE status = 'completed'
              AND ordered_at >= '2025-06-01' AND ordered_at < '2025-07-01'
        )
        SELECT may.cohort, COUNT(*), COUNT(*) - COUNT(june.customer_id)
        FROM may LEFT JOIN june ON june.customer_id = may.id
        WHERE may.cohort IN ('at_risk', 'retention_control')
        GROUP BY may.cohort ORDER BY may.cohort
    """).fetchall()
    assert rows == [("at_risk", 40, 30), ("retention_control", 40, 4)]


def test_each_order_reconciles_exactly_to_its_lines(database):
    assert (
        database.execute("""
        SELECT o.id FROM orders o JOIN order_items i ON i.order_id = o.id
        GROUP BY o.id, o.subtotal_cents, o.discount_cents, o.total_cents
        HAVING o.subtotal_cents <> SUM(i.quantity * i.unit_price_cents)
            OR o.discount_cents <> SUM(COALESCE(i.discount_cents, 0))
            OR o.total_cents <> SUM(i.line_total_cents)
    """).fetchall()
        == []
    )
    assert (
        database.execute("""
        SELECT o.id FROM orders o LEFT JOIN order_items i ON i.order_id = o.id
        WHERE i.id IS NULL
    """).fetchall()
        == []
    )


def test_refunds_are_partial_completed_and_not_earlier_than_the_order(database):
    assert (
        database.execute("""
        SELECT i.id FROM order_items i JOIN refunds r ON r.order_item_id = i.id
        GROUP BY i.id, i.line_total_cents
        HAVING SUM(r.amount_cents) > i.line_total_cents
    """).fetchall()
        == []
    )
    assert (
        database.execute("""
        SELECT r.id FROM refunds r JOIN orders o ON o.id = r.order_id
        WHERE o.status <> 'completed' OR r.refunded_at < o.ordered_at
    """).fetchall()
        == []
    )


def test_fanout_and_missing_status_filters_actually_change_the_answer(database):
    correct = database.execute(
        "SELECT SUM(total_cents) FROM orders WHERE status = 'completed'"
    ).fetchone()[0]
    fanout = database.execute("""
        SELECT SUM(o.total_cents) FROM orders o JOIN order_items i ON i.order_id = o.id
        WHERE o.status = 'completed'
    """).fetchone()[0]
    missing_filter = database.execute("SELECT SUM(total_cents) FROM orders").fetchone()[0]
    assert fanout > correct
    assert missing_filter > correct
    assert database.execute("""
        SELECT order_item_id FROM refunds GROUP BY order_item_id HAVING COUNT(*) > 1
    """).fetchall()


def test_nulls_and_month_boundaries_are_present_and_times_follow_signup(database):
    assert database.execute("SELECT COUNT(*) FROM customers WHERE email IS NULL").fetchone()[0] > 0
    assert (
        database.execute(
            "SELECT COUNT(*) FROM order_items WHERE discount_cents IS NULL"
        ).fetchone()[0]
        > 0
    )
    assert (
        database.execute("""
        SELECT o.id FROM orders o JOIN customers c ON c.id = o.customer_id
        WHERE o.ordered_at < c.signed_up_at
    """).fetchall()
        == []
    )
    assert (
        database.execute(
            "SELECT COUNT(*) FROM orders WHERE ordered_at LIKE '%T00:00:00+00:00'"
        ).fetchone()[0]
        >= 24
    )
    assert (
        database.execute(
            "SELECT COUNT(*) FROM orders WHERE ordered_at LIKE '%T23:59:59+00:00'"
        ).fetchone()[0]
        >= 24
    )
    for (timestamp,) in database.execute("SELECT ordered_at FROM orders"):
        assert datetime.fromisoformat(timestamp).utcoffset().total_seconds() == 0


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE products SET list_price_cents = -1 WHERE id = 1",
        "UPDATE orders SET status = 'unknown' WHERE id = 1",
        "UPDATE order_items SET quantity = 0 WHERE id = 1",
        "UPDATE orders SET total_cents = total_cents + 1 WHERE id = 1",
        "UPDATE customers SET region_id = 999 WHERE id = 1",
        "UPDATE refunds SET order_id = 1 WHERE id = 1",
    ],
)
def test_schema_rejects_invalid_values_and_broken_relationships(database, statement):
    with pytest.raises(sqlite3.IntegrityError):
        database.execute(statement)


def test_sql_export_escapes_text_and_survives_loading():
    dataset = generate()
    dataset.tables["customers"][0]["name"] = "O'Brien; -- ordinary customer text"
    with sqlite3.connect(":memory:") as db:
        db.executescript(render_sql(dataset, dialect="sqlite"))
        assert db.execute("SELECT name FROM customers WHERE id = 1").fetchone()[0] == (
            "O'Brien; -- ordinary customer text"
        )


def test_postgres_export_is_transactional_and_targets_a_fresh_schema():
    sql = render_sql(generate())
    assert "BEGIN;\n\nCREATE SCHEMA analytics_synthetic;" in sql
    assert "SET LOCAL search_path TO analytics_synthetic, pg_catalog;" in sql
    assert sql.endswith("COMMIT;\n")
    assert "DROP " not in sql
    assert "DELETE " not in sql


def test_cli_exports_with_expected_counts(tmp_path, capsys):
    target = tmp_path / "nested" / "synthetic.sql"
    assert main(["--output", str(target)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["seed"] == 42
    assert result["dialect"] == "postgres"
    assert result["rows"]["orders"] == 1968
    assert target.read_bytes() == render_sql(generate()).encode("utf-8")


def test_cli_never_overwrites_existing_output(tmp_path):
    target = tmp_path / "existing.sql"
    target.write_text("keep this", encoding="utf-8")
    with pytest.raises(SystemExit) as caught:
        main(["--output", str(target)])
    assert caught.value.code == 2
    assert target.read_text(encoding="utf-8") == "keep this"


@pytest.mark.parametrize("seed", [True, "42", None])
def test_generator_rejects_noninteger_seeds(seed):
    with pytest.raises(ValueError):
        generate(seed)
