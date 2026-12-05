"""Reference questions with independently stated ground-truth answers.

Expected values come from the Phase 1 truth key, not candidate query execution.
The clean query fixtures emulate question-only re-derivation; no LLM is measured.
"""

from dataclasses import dataclass

from app.verify.models import ComparisonOptions, ResultRule


@dataclass(frozen=True)
class Reference:
    id: str
    question: str
    dataset: str
    sql: str
    rederived_sql: str
    expected: int | str | tuple[tuple, ...]
    kind: str = "number"
    population_table: str | None = None
    metric_column: int = 0

    def expected_rows(self) -> list[list]:
        if isinstance(self.expected, tuple):
            return [list(row) for row in self.expected]
        return [[self.expected]]

    def options(self, *, exact: bool = False) -> ComparisonOptions:
        if exact or self.kind == "count":
            return ComparisonOptions(exact_numeric_columns=(self.metric_column,))
        return ComparisonOptions(numeric_columns=(self.metric_column,))

    def rules(self, upper_bound=None) -> tuple[ResultRule, ...]:
        return (
            ResultRule(
                column=self.metric_column, kind=self.kind, nonnegative=True, upper_bound=upper_bound
            ),
        )


def references() -> tuple[Reference, ...]:
    result = []
    for month, total, west in (
        (1, 8200000, 2000000),
        (2, 8610000, 2100000),
        (3, 9020000, 2200000),
        (4, 9430000, 2300000),
        (5, 9840000, 2400000),
        (6, 9550000, 1800000),
    ):
        window = (
            f"o.ordered_at >= '2025-{month:02d}-01T00:00:00Z' "
            f"AND o.ordered_at < '2025-{month + 1:02d}-01T00:00:00Z'"
        )
        for region, expected in ((None, total), ("West", west)):
            suffix = "" if region is None else "_west"
            join = "" if region is None else "JOIN regions r ON r.id=o.region_id"
            region_filter = "" if region is None else " AND r.name='West'"
            where = f"o.status='completed' AND {window}{region_filter}"
            result.append(
                Reference(
                    f"revenue_2025_{month:02d}{suffix}",
                    f"What was {'all-region' if region is None else 'West'} "
                    "completed-order revenue "
                    f"in UTC month 2025-{month:02d}, after discounts and before refunds, in cents?",
                    "synthetic_ecommerce",
                    f"SELECT SUM(o.total_cents) AS value FROM orders o {join} WHERE {where}",
                    "SELECT SUM(i.quantity*i.unit_price_cents-COALESCE(i.discount_cents,0)) "
                    "AS value "
                    f"FROM order_items i JOIN orders o ON o.id=i.order_id {join} WHERE {where}",
                    expected,
                )
            )
    for region, expected in (
        ("North", 16200000),
        ("South", 12150000),
        ("East", 13500000),
        ("West", 12800000),
    ):
        where = f"o.status='completed' AND r.name='{region}'"
        result.append(
            Reference(
                f"region_total_{region.lower()}",
                f"What is {region} completed-order revenue across the dataset, "
                "before refunds, in cents?",
                "synthetic_ecommerce",
                "SELECT SUM(o.total_cents) AS value FROM orders o "
                "JOIN regions r ON r.id=o.region_id "
                f"WHERE {where}",
                "SELECT SUM(i.line_total_cents) AS value FROM order_items i "
                "JOIN orders o ON o.id=i.order_id JOIN regions r ON r.id=o.region_id "
                f"WHERE {where}",
                expected,
            )
        )
    result.append(
        Reference(
            "completed_orders",
            "How many completed orders are recorded?",
            "synthetic_ecommerce",
            "SELECT COUNT(*) AS value FROM orders o WHERE o.status='completed'",
            "SELECT COUNT(DISTINCT o.id) AS value FROM orders o "
            "JOIN order_items i ON i.order_id=o.id "
            "WHERE o.status='completed'",
            1920,
            "count",
            "orders",
        )
    )
    for month, expected in ((5, 240), (6, 206)):
        window = (
            f"o.status='completed' AND o.ordered_at >= '2025-{month:02d}-01T00:00:00Z' "
            f"AND o.ordered_at < '2025-{month + 1:02d}-01T00:00:00Z'"
        )
        result.append(
            Reference(
                f"active_customers_{month}",
                "How many distinct customers placed a completed order "
                f"in UTC month 2025-{month:02d}?",
                "synthetic_ecommerce",
                f"SELECT COUNT(DISTINCT o.customer_id) AS value FROM orders o WHERE {window}",
                "SELECT COUNT(*) AS value FROM customers c WHERE EXISTS "
                f"(SELECT 1 FROM orders o WHERE o.customer_id=c.id AND {window})",
                expected,
                "count",
                "customers",
            )
        )
    result.extend(
        (
            Reference(
                "mispriced_units",
                "How many units have a charged price different from catalogue?",
                "synthetic_ecommerce",
                "SELECT SUM(i.quantity) AS value FROM order_items i "
                "JOIN products p ON p.id=i.product_id WHERE i.unit_price_cents<>p.list_price_cents",
                "SELECT SUM(CASE WHEN i.unit_price_cents<>p.list_price_cents THEN i.quantity "
                "ELSE 0 END) AS value FROM order_items i JOIN products p ON p.id=i.product_id",
                8,
                "count",
            ),
            Reference(
                "catalogue_price_gap",
                "What is the total catalogue-minus-charged price gap, in cents?",
                "synthetic_ecommerce",
                "SELECT SUM(i.quantity*(p.list_price_cents-i.unit_price_cents)) "
                "AS value FROM order_items i JOIN products p ON p.id=i.product_id "
                "WHERE i.unit_price_cents<>p.list_price_cents",
                "SELECT SUM(i.quantity*p.list_price_cents-i.quantity*i.unit_price_cents) AS value "
                "FROM order_items i JOIN products p ON p.id=i.product_id",
                92880,
            ),
            Reference(
                "refund_events",
                "How many partial refund events are recorded?",
                "synthetic_ecommerce",
                "SELECT COUNT(*) AS value FROM refunds",
                "SELECT SUM(1) AS value FROM refunds",
                261,
                "count",
                "refunds",
            ),
            Reference(
                "catalogue_products",
                "How many catalogue products exist?",
                "synthetic_ecommerce",
                "SELECT COUNT(*) AS value FROM products",
                "SELECT COUNT(DISTINCT sku) AS value FROM products",
                16,
                "count",
                "products",
            ),
            Reference(
                "campaign_rows",
                "How many public campaign records exist, not distinct people?",
                "uci_bank_marketing",
                "SELECT COUNT(*) AS value FROM contacts",
                "SELECT SUM(1) AS value FROM contacts",
                45211,
                "count",
                "contacts",
            ),
            Reference(
                "subscribed_rows",
                "How many public campaign records subscribed?",
                "uci_bank_marketing",
                "SELECT COUNT(*) AS value FROM contacts WHERE subscribed",
                "SELECT SUM(CASE WHEN subscribed THEN 1 ELSE 0 END) AS value FROM contacts",
                5289,
                "count",
                "contacts",
            ),
            Reference(
                "subscribed_percent",
                "What percentage of public campaign records subscribed?",
                "uci_bank_marketing",
                "SELECT ROUND(100.0*COUNT(*) FILTER (WHERE subscribed)"
                "/NULLIF(COUNT(*),0),2) AS value FROM contacts",
                "SELECT ROUND(100.0*AVG(CASE WHEN subscribed THEN 1.0 ELSE 0.0 END),2) "
                "AS value FROM contacts",
                "11.70",
                "percent",
            ),
        )
    )
    for cohort, expected in (("at_risk", "75.00"), ("retention_control", "10.00")):
        may = (
            "o.status='completed' AND o.ordered_at >= '2025-05-01T00:00:00Z' "
            "AND o.ordered_at < '2025-06-01T00:00:00Z'"
        )
        june = (
            "o.status='completed' AND o.ordered_at >= '2025-06-01T00:00:00Z' "
            "AND o.ordered_at < '2025-07-01T00:00:00Z'"
        )
        result.append(
            Reference(
                f"inactivity_{cohort}",
                f"What percentage of {cohort} customers active in May "
                "had no completed order in June 2025 (full UTC months)?",
                "synthetic_ecommerce",
                "WITH may AS (SELECT DISTINCT c.id FROM customers c "
                "JOIN orders o ON o.customer_id=c.id "
                f"WHERE c.cohort='{cohort}' AND {may}), june AS "
                f"(SELECT DISTINCT o.customer_id FROM orders o WHERE {june}) "
                "SELECT ROUND(100.0*SUM(CASE WHEN j.customer_id IS NULL THEN 1 ELSE 0 END)"
                "/NULLIF(COUNT(*),0),2) AS value FROM may m LEFT JOIN june j ON j.customer_id=m.id",
                "SELECT ROUND(100.0*SUM(CASE WHEN NOT EXISTS (SELECT 1 FROM orders o "
                f"WHERE o.customer_id=c.id AND {june}) THEN 1 ELSE 0 END)/NULLIF(COUNT(*),0),2) "
                f"AS value FROM customers c WHERE c.cohort='{cohort}' AND EXISTS "
                f"(SELECT 1 FROM orders o WHERE o.customer_id=c.id AND {may})",
                expected,
                "percent",
            )
        )
    result.extend(
        (
            Reference(
                "unknown_contact",
                "How many public campaign records have unknown contact method?",
                "uci_bank_marketing",
                "SELECT COUNT(*) AS value FROM contacts WHERE contact_method IS NULL",
                "SELECT COUNT(*)-COUNT(contact_method) AS value FROM contacts",
                13020,
                "count",
                "contacts",
            ),
            Reference(
                "all_customers_including_no_refunds",
                "How many customer records exist, including customers who never received a refund?",
                "synthetic_ecommerce",
                "SELECT COUNT(DISTINCT c.id) AS value FROM customers c "
                "LEFT JOIN orders o ON o.customer_id=c.id LEFT JOIN refunds r ON r.order_id=o.id",
                "SELECT COUNT(*) AS value FROM customers",
                240,
                "count",
                "customers",
            ),
        )
    )
    result.extend(
        (
            Reference(
                "grouped_region_revenue",
                "Show completed-order revenue by region, before refunds, in cents.",
                "synthetic_ecommerce",
                "SELECT r.name AS region, SUM(o.total_cents) AS value "
                "FROM orders o JOIN regions r ON r.id=o.region_id WHERE o.status='completed' "
                "GROUP BY r.name ORDER BY r.name",
                "SELECT r.name AS region, SUM(i.line_total_cents) AS value FROM order_items i "
                "JOIN orders o ON o.id=i.order_id JOIN regions r ON r.id=o.region_id "
                "WHERE o.status='completed' GROUP BY r.name ORDER BY r.name",
                (("East", 13500000), ("North", 16200000), ("South", 12150000), ("West", 12800000)),
                metric_column=1,
            ),
            Reference(
                "grouped_active_customers",
                "Show distinct customers with completed orders "
                "by UTC month for 2025-05 and 2025-06.",
                "synthetic_ecommerce",
                "SELECT TO_CHAR(o.ordered_at AT TIME ZONE 'UTC','YYYY-MM') AS month, "
                "COUNT(DISTINCT o.customer_id) AS value FROM orders o WHERE o.status='completed' "
                "AND o.ordered_at >= '2025-05-01T00:00:00Z' "
                "AND o.ordered_at < '2025-07-01T00:00:00Z' "
                "GROUP BY 1 ORDER BY 1",
                "SELECT TO_CHAR(x.period,'YYYY-MM') AS month, COUNT(*) AS value FROM "
                "(SELECT DISTINCT o.customer_id, DATE_TRUNC('month',o.ordered_at) AS period "
                "FROM orders o WHERE o.status='completed' "
                "AND o.ordered_at >= '2025-05-01T00:00:00Z' "
                "AND o.ordered_at < '2025-07-01T00:00:00Z') x GROUP BY x.period ORDER BY x.period",
                (("2025-05", 240), ("2025-06", 206)),
                "count",
                "customers",
                1,
            ),
        )
    )
    return tuple(result)
