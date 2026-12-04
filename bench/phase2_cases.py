"""Explicit scripted provider fixtures; these do not measure a live model."""

import json
from dataclasses import dataclass

import httpx

from app.config import Settings
from app.providers import ChatCompletionProvider


@dataclass(frozen=True)
class AnalystCase:
    id: str
    question: str
    dataset: str
    sql: str
    narrative: str
    expected_rows: tuple[tuple, ...]


CASES = (
    AnalystCase(
        "may_revenue",
        "What was completed-order revenue in May 2025, in cents?",
        "synthetic_ecommerce",
        """
        SELECT SUM(total_cents) AS revenue_cents FROM orders
        WHERE status='completed' AND ordered_at >= '2025-05-01T00:00:00Z'
          AND ordered_at < '2025-06-01T00:00:00Z'
    """,
        "May completed-order revenue was 9,840,000 cents before refunds.",
        (("9840000",),),
    ),
    AnalystCase(
        "monthly_revenue",
        "Show completed-order revenue by UTC month, in cents.",
        "synthetic_ecommerce",
        """
        SELECT TO_CHAR(ordered_at AT TIME ZONE 'UTC', 'YYYY-MM') AS month,
               SUM(total_cents) AS revenue_cents FROM orders WHERE status='completed'
        GROUP BY 1 ORDER BY 1
    """,
        "The result shows six UTC months of completed-order revenue before refunds.",
        (
            ("2025-01", "8200000"),
            ("2025-02", "8610000"),
            ("2025-03", "9020000"),
            ("2025-04", "9430000"),
            ("2025-05", "9840000"),
            ("2025-06", "9550000"),
        ),
    ),
    AnalystCase(
        "west_revenue",
        "Compare West completed-order revenue in May and June 2025.",
        "synthetic_ecommerce",
        """
        SELECT TO_CHAR(o.ordered_at AT TIME ZONE 'UTC', 'YYYY-MM') AS month,
               SUM(o.total_cents) AS revenue_cents FROM orders o JOIN regions r ON r.id=o.region_id
        WHERE o.status='completed' AND r.name='West'
          AND o.ordered_at >= '2025-05-01T00:00:00Z' AND o.ordered_at < '2025-07-01T00:00:00Z'
        GROUP BY 1 ORDER BY 1
    """,
        "West revenue was 2,400,000 cents in May and 1,800,000 cents in June, before refunds.",
        (("2025-05", "2400000"), ("2025-06", "1800000")),
    ),
    AnalystCase(
        "customer_count",
        "How many customer records are there?",
        "synthetic_ecommerce",
        "SELECT COUNT(*) AS customers FROM customers",
        "There are 240 customer records.",
        ((240,),),
    ),
    AnalystCase(
        "product_count",
        "How many distinct catalogue SKUs are there?",
        "synthetic_ecommerce",
        "SELECT COUNT(DISTINCT sku) AS products FROM products",
        "There are 16 distinct catalogue SKUs.",
        ((16,),),
    ),
    AnalystCase(
        "pricing_mismatch",
        "How many order lines differ from their catalogue unit price?",
        "synthetic_ecommerce",
        """
        SELECT COUNT(*) AS mismatched_lines FROM order_items i
        JOIN products p ON p.id=i.product_id WHERE i.unit_price_cents<>p.list_price_cents
    """,
        "Eight order lines have a unit price different from catalogue.",
        ((8,),),
    ),
    AnalystCase(
        "refund_count",
        "How many partial refund events are recorded?",
        "synthetic_ecommerce",
        "SELECT COUNT(*) AS refund_events FROM refunds",
        "There are 261 partial refund events.",
        ((261,),),
    ),
    AnalystCase(
        "completed_count",
        "How many completed orders are there?",
        "synthetic_ecommerce",
        "WITH completed AS (SELECT id FROM orders WHERE status='completed') "
        "SELECT COUNT(*) AS completed_orders FROM completed",
        "There are 1,920 completed orders.",
        ((1920,),),
    ),
    AnalystCase(
        "public_count",
        "How many public campaign records are there?",
        "uci_bank_marketing",
        "SELECT COUNT(*) AS campaign_records FROM contacts",
        "There are 45,211 campaign records; they are not necessarily distinct people.",
        ((45211,),),
    ),
    AnalystCase(
        "subscription_rate",
        "How many public campaign rows subscribed, and what percentage?",
        "uci_bank_marketing",
        """
        SELECT COUNT(*) FILTER (WHERE subscribed) AS subscribed_rows,
               ROUND(100.0 * COUNT(*) FILTER (WHERE subscribed) / NULLIF(COUNT(*),0),2) AS percent
        FROM contacts
    """,
        "There are 5,289 subscribed campaign rows, or 11.70% of campaign records.",
        ((5289, "11.70"),),
    ),
)
CASE_BY_ID = {case.id: case for case in CASES}


def fixture_provider(settings: Settings, case: AnalystCase) -> ChatCompletionProvider:
    def respond(request: httpx.Request) -> httpx.Response:
        schema = json.loads(request.content)["response_format"]["json_schema"]["name"]
        if schema == "SqlDraft":
            content = {"sql": case.sql}
        elif schema == "NarrativeDraft":
            content = {
                "text": case.narrative,
                "caveats": ["Scripted model fixture. This draft has not been verified."],
            }
        else:
            return httpx.Response(400)
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(content)}}]
            },
        )

    config = Settings(
        **(
            settings.model_dump()
            | {
                "model_api_key": "offline-fixture-not-a-real-key",
                "model_base_url": "https://provider.invalid/v1",
                "model_name": "scripted-analyst",
            }
        )
    )
    return ChatCompletionProvider(config, transport=httpx.MockTransport(respond))
