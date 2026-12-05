"""Twenty hand-annotated narrative fixtures; no live extraction accuracy is claimed."""

import json
from dataclasses import dataclass, replace
from uuid import uuid4

import httpx

from app.config import Settings
from app.models import ExtractedClaims, QueryRecord
from app.providers import ChatCompletionProvider
from bench.phase2_cases import CASE_BY_ID, AnalystCase

WEST_SQL = CASE_BY_ID["west_revenue"].sql
MAY_SQL = CASE_BY_ID["may_revenue"].sql
PERCENT_SQL = (
    "SELECT ROUND(100.0*COUNT(*) FILTER(WHERE subscribed)/NULLIF(COUNT(*),0),2) "
    "AS percent FROM contacts"
)
WEST_ROWS = [["2025-05", "2400000"], ["2025-06", "1800000"]]


def number(token, cells, unit="number", operation="cell"):
    return token, cells, unit, operation


def annotation(paragraph, parts):
    claims = []
    for text, kind, numbers in parts:
        start = paragraph.index(text)
        assertions = []
        for token, cells, unit, operation in numbers:
            a = text.index(token)
            assertions.append(
                {
                    "span": {"start": a, "end": a + len(token)},
                    "operation": operation,
                    "unit": unit,
                    "cells": [{"row_index": row, "column_index": column} for row, column in cells],
                }
            )
        claims.append(
            {
                "text": text,
                "type": kind,
                "source_span": {"start": start, "end": start + len(text)},
                "assertions": assertions,
                "labels": [],
            }
        )
    return ExtractedClaims.model_validate({"claims": claims})


@dataclass(frozen=True)
class ClaimCase:
    id: str
    paragraph: str
    sql: str
    columns: list[str]
    rows: list[list]
    extraction: ExtractedClaims
    expected: tuple[str, ...]
    dataset: str = "synthetic_ecommerce"

    def query(self):
        return QueryRecord(
            run_id=uuid4(),
            role="primary",
            sql=self.sql,
            result_columns=self.columns,
            result_rows=self.rows,
            row_count=len(self.rows),
            runtime_ms=1,
        )


def claim_cases() -> tuple[ClaimCase, ...]:
    cases = []

    def add(id, text, sql, columns, rows, kind, bindings, expected, dataset="synthetic_ecommerce"):
        cases.append(
            ClaimCase(
                id,
                text,
                sql,
                columns,
                rows,
                annotation(text, [(text, kind, bindings)]),
                (expected,),
                dataset,
            )
        )

    add(
        "cents",
        "Revenue was 9,840,000 cents.",
        MAY_SQL,
        ["revenue_cents"],
        [["9840000"]],
        "numeric",
        [number("9,840,000", [(0, 0)], "usd_cents")],
        "supported",
    )
    add(
        "dollars",
        "Revenue was $98,400.",
        MAY_SQL,
        ["revenue_cents"],
        [["9840000"]],
        "numeric",
        [number("$98,400", [(0, 0)], "usd")],
        "supported",
    )
    add(
        "rounded_percent",
        "Subscribed rows were 11.7% of records.",
        PERCENT_SQL,
        ["percent"],
        [["11.70"]],
        "numeric",
        [number("11.7%", [(0, 0)], "percent")],
        "supported",
        "uci_bank_marketing",
    )
    add(
        "percent_drift",
        "Subscribed rows were 11.8% of records.",
        PERCENT_SQL,
        ["percent"],
        [["11.70"]],
        "numeric",
        [number("11.8%", [(0, 0)], "percent")],
        "contradicted",
        "uci_bank_marketing",
    )
    add(
        "money_drift",
        "Revenue was 9,000,000 cents.",
        MAY_SQL,
        ["revenue_cents"],
        [["9840000"]],
        "numeric",
        [number("9,000,000", [(0, 0)], "usd_cents")],
        "contradicted",
    )
    add(
        "customer_count",
        "There are 240 customers.",
        "SELECT COUNT(*) AS customers FROM customers",
        ["customers"],
        [[240]],
        "numeric",
        [number("240", [(0, 0)], "count")],
        "supported",
    )
    add(
        "null",
        "Revenue was 100 cents.",
        MAY_SQL,
        ["revenue_cents"],
        [[None]],
        "numeric",
        [number("100", [(0, 0)], "usd_cents")],
        "unverifiable",
    )
    add(
        "missing_evidence",
        "There were 12 orders.",
        "SELECT id FROM orders WHERE FALSE",
        ["id"],
        [],
        "numeric",
        [],
        "unverifiable",
    )
    add(
        "causal",
        "Revenue fell because prices changed.",
        WEST_SQL,
        ["month", "revenue_cents"],
        WEST_ROWS,
        "causal",
        [],
        "unverifiable",
    )
    add(
        "comparison",
        "West revenue fell from $24,000 to $18,000.",
        WEST_SQL,
        ["month", "revenue_cents"],
        WEST_ROWS,
        "comparison",
        [number("$24,000", [(0, 1)], "usd"), number("$18,000", [(1, 1)], "usd")],
        "supported",
    )
    add(
        "percent_change",
        "West revenue fell 25%.",
        WEST_SQL,
        ["month", "revenue_cents"],
        WEST_ROWS,
        "trend",
        [number("25%", [(0, 1), (1, 1)], "percent", "percent_change")],
        "supported",
    )
    add(
        "wrong_direction",
        "West revenue rose 25%.",
        WEST_SQL,
        ["month", "revenue_cents"],
        WEST_ROWS,
        "trend",
        [number("25%", [(0, 1), (1, 1)], "percent", "percent_change")],
        "contradicted",
    )
    add(
        "zero_baseline",
        "West revenue rose 25%.",
        WEST_SQL,
        ["month", "revenue_cents"],
        [["2025-05", "0"], ["2025-06", "100"]],
        "trend",
        [number("25%", [(0, 1), (1, 1)], "percent", "percent_change")],
        "unverifiable",
    )
    ratio_sql = (
        "SELECT COUNT(*) FILTER(WHERE subscribed) AS subscribers, COUNT(*) AS records FROM contacts"
    )
    add(
        "ratio",
        "Subscribed records represent 11.70% of campaign rows.",
        ratio_sql,
        ["subscribers", "records"],
        [[5289, 45211]],
        "numeric",
        [number("11.70%", [(0, 0), (0, 1)], "percent", "ratio_percent")],
        "supported",
        "uci_bank_marketing",
    )
    first, second = "There are 240 customers.", "There are 16 products."
    paragraph = first + " " + second
    sql = (
        "SELECT COUNT(DISTINCT c.id) AS customers, COUNT(DISTINCT i.product_id) AS products "
        "FROM customers c JOIN orders o ON o.customer_id=c.id JOIN order_items i ON i.order_id=o.id"
    )
    cases.append(
        ClaimCase(
            "two_facts",
            paragraph,
            sql,
            ["customers", "products"],
            [[240, 16]],
            annotation(
                paragraph,
                [
                    (first, "numeric", [number("240", [(0, 0)], "count")]),
                    (second, "numeric", [number("16", [(0, 1)], "count")]),
                ],
            ),
            ("supported", "supported"),
        )
    )
    add(
        "recommendation",
        "Notify the regional lead.",
        WEST_SQL,
        ["month", "revenue_cents"],
        WEST_ROWS,
        "other",
        [],
        "unverifiable",
    )
    add(
        "misclassified_causal",
        "Revenue fell 25% because pricing changed.",
        WEST_SQL,
        ["month", "revenue_cents"],
        WEST_ROWS,
        "numeric",
        [number("25%", [(0, 1), (1, 1)], "percent", "percent_change")],
        "unverifiable",
    )
    add(
        "date_context",
        "May 2025 revenue was 9,840,000 cents.",
        MAY_SQL,
        ["revenue_cents"],
        [["9840000"]],
        "numeric",
        [number("9,840,000", [(0, 0)], "usd_cents")],
        "supported",
    )
    add(
        "wrong_region",
        "South revenue was 2,400,000 cents.",
        WEST_SQL,
        ["month", "revenue_cents"],
        WEST_ROWS,
        "numeric",
        [number("2,400,000", [(0, 1)], "usd_cents")],
        "unverifiable",
    )
    add(
        "precision",
        "The value is 1.000000000000000001.",
        "SELECT 1.000000000000000001 AS value",
        ["value"],
        [["1.000000000000000001"]],
        "numeric",
        [number("1.000000000000000001", [(0, 0)])],
        "supported",
    )
    return tuple(cases)


def demo_case():
    paragraphs = [
        "West revenue was 2,400,000 cents in May 2025.",
        "West revenue was 1,900,000 cents in June 2025.",
        "The drop was caused by pricing.",
    ]
    paragraph = " ".join(paragraphs)
    case = replace(CASE_BY_ID["west_revenue"], id="claim_ledger_demo", narrative=paragraph)
    extraction = annotation(
        paragraph,
        [
            (paragraphs[0], "numeric", [number("2,400,000", [(0, 1)], "usd_cents")]),
            (paragraphs[1], "numeric", [number("1,900,000", [(1, 1)], "usd_cents")]),
            (paragraphs[2], "causal", []),
        ],
    )
    return case, extraction


def fixture_provider(
    settings: Settings, *, case: AnalystCase | None = None, extraction: ExtractedClaims
) -> ChatCompletionProvider:
    def respond(request):
        name = json.loads(request.content)["response_format"]["json_schema"]["name"]
        if name == "ExtractedClaims":
            content = extraction.model_dump(mode="json")
        elif name == "SqlDraft" and case is not None:
            content = {"sql": case.sql}
        elif name == "NarrativeDraft" and case is not None:
            content = {
                "text": case.narrative,
                "caveats": ["Scripted fixture; semantic judgement is pending."],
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
                "model_api_key": "claim-fixture-not-a-key",
                "model_base_url": "https://provider.invalid/v1",
                "model_name": "scripted-claim-fixture",
            }
        )
    )
    return ChatCompletionProvider(config, transport=httpx.MockTransport(respond))
