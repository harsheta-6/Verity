import json
from dataclasses import replace

import httpx

from app.config import Settings
from app.models import ClaimDraft, ExtractedClaims, TextSpan
from app.providers import ChatCompletionProvider
from app.verify.routing_models import ComparabilityCheck, OutlierCheck, SampleCheck
from app.verify.statistical_models import OutlierRule, PeriodContext, SampleSizeRule
from bench.claim_cases import demo_case as mechanical_demo


def demo_case():
    case, extraction = mechanical_demo()
    text = "The result is grouped by month."
    narrative = case.narrative + " " + text
    draft = ClaimDraft(
        text=text,
        type="other",
        source_span=TextSpan(
            start=len(case.narrative) + 1,
            end=len(narrative),
        ),
    )
    return replace(case, id="tiered_ledger_demo", narrative=narrative), ExtractedClaims(
        claims=[*extraction.claims, draft]
    )


def judge_provider(settings, draft=None, *, requests=None):
    def respond(request):
        body = json.loads(request.content)
        context = json.loads(body["messages"][-1]["content"])
        if set(context) != {"claim", "sql", "result"} or set(context["claim"]) != {"text", "type"}:
            raise AssertionError("Judge received context outside its isolation boundary")
        if requests is not None:
            requests.append(body)
        content = draft or {
            "status": "supported",
            "confidence": 0.95,
            "reason": "Scripted fixture: SQL groups the displayed results by month.",
            "cells": [{"row_index": 0, "column_index": 0}],
        }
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
                "model_api_key": "judge-fixture-not-a-key",
                "model_base_url": "https://judge.invalid/v1",
                "model_name": "scripted-independent-judge",
            }
        )
    )
    return ChatCompletionProvider(config, transport=httpx.MockTransport(respond))


def _period(start="2025-05-01T00:00:00Z", end="2025-06-01T00:00:00Z", **kwargs):
    return PeriodContext(
        **(
            {
                "start": start,
                "end": end,
                "population_columns": (0,),
                "population_definition": "eligible customer IDs",
                "metric_unit": "number",
            }
            | kwargs
        )
    )


def statistical_cases():
    cases = []
    for name, sql, expected, risk in (
        ("small_catalogue", "SELECT COUNT(*) FROM products", 16, True),
        ("large_customers", "SELECT COUNT(*) FROM customers", 240, False),
        ("empty_group_count", "SELECT COUNT(*) FROM orders WHERE FALSE", 0, True),
    ):
        cases.append(
            {
                "id": name,
                "sql": sql,
                "text": f"There are {expected} records.",
                "unit": "count",
                "expected_risk": risk,
                "plan": SampleCheck(sql=sql, rule=SampleSizeRule(count_column=0)),
            }
        )
    for name, expression, n, expected, risk in (
        ("upper_tail_spike", "CASE WHEN id=100 THEN 10001 ELSE 1 END", 100, 101, True),
        ("constant_mean", "10", 100, 10, False),
        ("zero_mean_shift", "CASE WHEN id=100 THEN 99 ELSE -1 END", 100, 0, True),
        ("constant_zero", "0", 100, 0, False),
        ("insufficient_tail", "10", 99, 10, True),
    ):
        source = f"FROM customers WHERE id <= {n}"
        cases.append(
            {
                "id": name,
                "sql": f"SELECT AVG({expression}) AS value {source}",
                "text": f"The mean is {expected}.",
                "unit": "number",
                "expected_risk": risk,
                "plan": OutlierCheck(
                    sql=f"SELECT {expression} AS value {source} ORDER BY id",
                    rule=OutlierRule(value_column=0, reference_value=50),
                ),
            }
        )
    left_sql = "SELECT id FROM customers WHERE id <= 100"
    for name, right_sql, right_period, risk in (
        (
            "same_population",
            left_sql,
            _period("2025-07-01T00:00:00Z", "2025-08-01T00:00:00Z"),
            False,
        ),
        ("shorter_period", left_sql, _period("2025-06-01T00:00:00Z", "2025-07-01T00:00:00Z"), True),
        (
            "equal_count_changed_members",
            "SELECT id FROM customers WHERE id > 1 AND id <= 101",
            _period(),
            True,
        ),
        (
            "changed_definition",
            left_sql,
            _period(population_definition="different eligibility"),
            True,
        ),
    ):
        cases.append(
            {
                "id": name,
                "sql": "SELECT AVG(1) FROM customers WHERE id <= 100",
                "text": "The mean is 1.",
                "unit": "number",
                "expected_risk": risk,
                "plan": ComparabilityCheck(
                    left_sql=left_sql,
                    right_sql=right_sql,
                    left_period=_period(),
                    right_period=right_period,
                ),
            }
        )
    return cases
