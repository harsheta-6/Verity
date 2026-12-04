"""Independent PostgreSQL checks for the planted synthetic dataset truths."""

from dataclasses import dataclass


@dataclass(frozen=True)
class TruthCheck:
    name: str
    sql: str
    expected: tuple[tuple, ...]


CHECKS = (
    TruthCheck(
        "regional_monthly_revenue_cents",
        """
        SELECT TO_CHAR(o.ordered_at AT TIME ZONE 'UTC', 'YYYY-MM'),
               SUM(o.total_cents) FILTER (WHERE r.name = 'North'),
               SUM(o.total_cents) FILTER (WHERE r.name = 'South'),
               SUM(o.total_cents) FILTER (WHERE r.name = 'East'),
               SUM(o.total_cents) FILTER (WHERE r.name = 'West')
        FROM analytics_synthetic.orders o
        JOIN analytics_synthetic.regions r ON r.id = o.region_id
        WHERE o.status = 'completed' GROUP BY 1 ORDER BY 1
        """,
        (
            ("2025-01", 2400000, 1800000, 2000000, 2000000),
            ("2025-02", 2520000, 1890000, 2100000, 2100000),
            ("2025-03", 2640000, 1980000, 2200000, 2200000),
            ("2025-04", 2760000, 2070000, 2300000, 2300000),
            ("2025-05", 2880000, 2160000, 2400000, 2400000),
            ("2025-06", 3000000, 2250000, 2500000, 1800000),
        ),
    ),
    TruthCheck(
        "monthly_revenue_cents",
        """
        SELECT TO_CHAR(ordered_at AT TIME ZONE 'UTC', 'YYYY-MM'), SUM(total_cents)
        FROM analytics_synthetic.orders WHERE status = 'completed'
        GROUP BY 1 ORDER BY 1
    """,
        (
            ("2025-01", 8200000),
            ("2025-02", 8610000),
            ("2025-03", 9020000),
            ("2025-04", 9430000),
            ("2025-05", 9840000),
            ("2025-06", 9550000),
        ),
    ),
    TruthCheck(
        "west_revenue_drop",
        """
        SELECT TO_CHAR(o.ordered_at AT TIME ZONE 'UTC', 'YYYY-MM'), SUM(o.total_cents)
        FROM analytics_synthetic.orders o
        JOIN analytics_synthetic.regions r ON r.id = o.region_id
        WHERE o.status = 'completed' AND r.name = 'West'
          AND o.ordered_at >= '2025-05-01T00:00:00Z'
          AND o.ordered_at < '2025-07-01T00:00:00Z'
        GROUP BY 1 ORDER BY 1
    """,
        (("2025-05", 2400000), ("2025-06", 1800000)),
    ),
    TruthCheck(
        "pricing_error",
        """
        SELECT p.sku, p.list_price_cents, i.unit_price_cents, r.name,
               TO_CHAR(o.ordered_at AT TIME ZONE 'UTC', 'YYYY-MM'), o.status,
               COUNT(*), SUM(i.quantity),
               SUM(i.quantity * (p.list_price_cents - i.unit_price_cents))
        FROM analytics_synthetic.order_items i
        JOIN analytics_synthetic.products p ON p.id = i.product_id
        JOIN analytics_synthetic.orders o ON o.id = i.order_id
        JOIN analytics_synthetic.regions r ON r.id = o.region_id
        WHERE i.unit_price_cents <> p.list_price_cents
        GROUP BY 1, 2, 3, 4, 5, 6
    """,
        (("EARBUDS", 12900, 1290, "West", "2025-06", "completed", 8, 8, 92880),),
    ),
    TruthCheck(
        "cohort_inactivity",
        """
        WITH may AS (
            SELECT DISTINCT c.id, c.cohort FROM analytics_synthetic.customers c
            JOIN analytics_synthetic.orders o ON o.customer_id = c.id
            WHERE o.status = 'completed'
              AND o.ordered_at >= '2025-05-01T00:00:00Z'
              AND o.ordered_at < '2025-06-01T00:00:00Z'
        ), june AS (
            SELECT DISTINCT customer_id FROM analytics_synthetic.orders
            WHERE status = 'completed'
              AND ordered_at >= '2025-06-01T00:00:00Z'
              AND ordered_at < '2025-07-01T00:00:00Z'
        )
        SELECT may.cohort, COUNT(*), COUNT(*) - COUNT(june.customer_id)
        FROM may LEFT JOIN june ON june.customer_id = may.id
        GROUP BY may.cohort ORDER BY may.cohort
    """,
        (("at_risk", 40, 30), ("baseline", 160, 0), ("retention_control", 40, 4)),
    ),
    TruthCheck(
        "line_reconciliation_errors",
        """
        SELECT COUNT(*) FROM (
            SELECT o.id FROM analytics_synthetic.orders o
            JOIN analytics_synthetic.order_items i ON i.order_id = o.id
            GROUP BY o.id, o.subtotal_cents, o.discount_cents, o.total_cents
            HAVING o.subtotal_cents <> SUM(i.quantity * i.unit_price_cents)
                OR o.discount_cents <> SUM(COALESCE(i.discount_cents, 0))
                OR o.total_cents <> SUM(i.line_total_cents)
        ) bad
    """,
        ((0,),),
    ),
    TruthCheck(
        "over_refunded_items",
        """
        SELECT COUNT(*) FROM (
            SELECT i.id FROM analytics_synthetic.order_items i
            JOIN analytics_synthetic.refunds r ON r.order_item_id = i.id
            GROUP BY i.id, i.line_total_cents HAVING SUM(r.amount_cents) > i.line_total_cents
        ) bad
    """,
        ((0,),),
    ),
)
