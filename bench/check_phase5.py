"""Real PostgreSQL tier diagnostics with explicitly scripted model responses."""

import argparse
import asyncio
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from app.agents.analyst import Analyst
from app.agents.extractor import ClaimExtractor, bind_extraction
from app.agents.judge import LLMJudge
from app.agents.rederive import Rederiver
from app.claims.service import ClaimReviewer
from app.claims.text import mentions
from app.config import get_settings
from app.datasets import get_dataset
from app.ledger import Ledger
from app.logging import configure_logging, run_context
from app.models import Claim
from app.sandbox.executor import SandboxedExecutor
from app.schema import SchemaInspector
from app.verify.router import StatisticsRunner, TierRouter
from app.verify.tier1 import Tier1Verifier, assess_query
from bench.claim_cases import annotation, fixture_provider, number
from bench.phase2_cases import AnalystCase
from bench.phase5_cases import demo_case, judge_provider, statistical_cases
from bench.run import run_benchmark


async def full_review(settings, statistical_case=None, *, planner=None):
    ledger = Ledger(settings.database_url)
    await asyncio.to_thread(ledger.initialize)
    inspector = SchemaInspector(settings.analytics_database_url)
    executor = SandboxedExecutor(settings.analytics_database_url)
    if statistical_case is None:
        case, extraction = demo_case()
    else:
        item = statistical_case
        case = AnalystCase(
            item["id"],
            "Report the controlled fixture metric.",
            "synthetic_ecommerce",
            item["sql"],
            item["text"],
            (),
        )
        mention = mentions(case.narrative)[0]
        token = case.narrative[mention.start : mention.end]
        extraction = annotation(
            case.narrative, [(case.narrative, "numeric", [number(token, [(0, 0)], item["unit"])])]
        )
        if planner is None:

            def planner(*_):
                return [item["plan"]]

    async with (
        fixture_provider(settings, case=case, extraction=extraction) as provider,
        fixture_provider(settings, case=case, extraction=extraction) as rederive_provider,
        judge_provider(settings) as independent,
    ):
        analysis = await Analyst(
            provider, inspector, executor, ledger, provider_mode="fixture"
        ).analyze(case.question, case.dataset)
        if analysis.run.status != "completed":
            raise AssertionError("Routed demo analysis failed")
        reviewer = ClaimReviewer(
            ClaimExtractor(provider),
            Tier1Verifier(Rederiver(rederive_provider, executor)),
            inspector,
            ledger,
            mode="fixture",
            router=TierRouter(
                LLMJudge(independent, analyst_model=provider.model_name),
                StatisticsRunner(executor),
                planner,
            ),
        )
        result = await reviewer.review(analysis.run.id)
        if await reviewer.review(analysis.run.id) != result:
            raise AssertionError("Routed review was not idempotent")
    snapshot = ledger.get_review(result.run.id)
    if ledger.get(result.run.id) != result or snapshot.verdicts != result.verdicts:
        raise AssertionError("Routed review did not round-trip")
    return result, snapshot


async def statistical_corpus(settings):
    executor = SandboxedExecutor(settings.analytics_database_url)
    dataset = get_dataset("synthetic_ecommerce")
    schema = await asyncio.to_thread(
        SchemaInspector(settings.analytics_database_url).inspect, dataset
    )
    records = []
    for item in statistical_cases():
        run_id = uuid4()
        with run_context(run_id):
            primary = await asyncio.to_thread(executor.execute, item["sql"], dataset, run_id)
            rederived = await asyncio.to_thread(
                executor.execute, item["sql"], dataset, run_id, role="rederived"
            )
            if primary.error or rederived.error:
                raise AssertionError("Statistical corpus SQL failed")
            assessment = assess_query(primary, schema, rederived)
            text = item["text"]
            token = mentions(text)[0]
            extraction = annotation(
                text,
                [
                    (
                        text,
                        "numeric",
                        [number(text[token.start : token.end], [(0, 0)], item["unit"])],
                    )
                ],
            )
            claim = bind_extraction(text, extraction, primary)[0]

            def planner(*_, plan=item["plan"]):
                return [plan]

            routed = await TierRouter(None, StatisticsRunner(executor), planner).verify(
                claim, primary, dataset, assessment
            )
            if routed.route.mechanical.status != "supported":
                raise AssertionError(f"Tier 1 control did not pass: {item['id']}")
            blocked = routed.route.final.status != "supported"
            if blocked != item["expected_risk"]:
                raise AssertionError(f"Unexpected statistical risk outcome: {item['id']}")
            records.append(
                {
                    "id": item["id"],
                    "expected_risk": item["expected_risk"],
                    "tier_1_blocked": False,
                    "tier_2_blocked": blocked,
                    "query": primary.model_dump(mode="json"),
                    "rederived_query": rederived.model_dump(mode="json"),
                    "routing": routed.model_dump(mode="json"),
                }
            )
    risks = [record for record in records if record["expected_risk"]]
    controls = [record for record in records if not record["expected_risk"]]
    return {
        "scope": "Risk diagnostics, not wrong-answer detection or statistical significance",
        "risk_cases": len(risks),
        "safe_controls": len(controls),
        "tier_1_risk_flags": 0,
        "tier_2_additional_risk_flags": sum(record["tier_2_blocked"] for record in risks),
        "false_positive_controls": sum(record["tier_2_blocked"] for record in controls),
        "cases": records,
    }


async def semantic_corpus(settings):
    executor = SandboxedExecutor(settings.analytics_database_url)
    dataset = get_dataset("synthetic_ecommerce")
    schema = await asyncio.to_thread(
        SchemaInspector(settings.analytics_database_url).inspect, dataset
    )
    case, _ = demo_case()
    run_id = uuid4()
    primary = await asyncio.to_thread(executor.execute, case.sql, dataset, run_id)
    rederived = await asyncio.to_thread(
        executor.execute, case.sql, dataset, run_id, role="rederived"
    )
    assessment = assess_query(primary, schema, rederived, question=case.question)
    cases = [
        ("grouping", "The result is grouped by month.", "other", "supported"),
        ("filter", "The query filters completed orders.", "other", "supported"),
        ("wrong_group", "The query groups by customer.", "other", "contradicted"),
        ("wrong_metric", "The result reports catalogue prices.", "other", "contradicted"),
        ("recommendation", "Notify the regional lead.", "other", "unverifiable"),
        ("absent_profit", "The result proves profitability.", "other", "unverifiable"),
        ("causal", "Pricing caused the revenue drop.", "causal", "unverifiable"),
        ("mislabeled_cause", "Revenue fell because pricing changed.", "other", "unverifiable"),
    ]
    records = []
    for name, text, kind, expected in cases:
        claim = Claim(run_id=run_id, linked_query=primary.id, text=text, type=kind)
        requests = []
        draft = {
            "status": expected,
            "confidence": 0.95,
            "reason": f"Scripted semantic contract fixture: {name}",
            "cells": [],
        }
        async with judge_provider(settings, draft, requests=requests) as provider:
            routed = await TierRouter(
                LLMJudge(provider, analyst_model="scripted-claim-fixture")
            ).verify(claim, primary, dataset, assessment)
        if routed.route.final.status != expected:
            raise AssertionError(f"Unexpected semantic contract outcome: {name}")
        records.append(
            {
                "id": name,
                "text": text,
                "expected_status": expected,
                "judge_requests": len(requests),
                "routing": routed.model_dump(mode="json"),
            }
        )
    return {
        "scope": "Scripted judge/routing contracts; live semantic accuracy is not measured",
        "query": primary.model_dump(mode="json"),
        "cases": records,
        "tier_3_additional_supported": sum(
            record["routing"]["route"]["final"]["status"] == "supported" for record in records
        ),
        "tier_3_additional_contradicted": sum(
            record["routing"]["route"]["final"]["status"] == "contradicted" for record in records
        ),
        "causal_provider_calls": sum(
            record["judge_requests"]
            for record in records
            if record["id"] in ("causal", "mislabeled_cause")
        ),
        "false_supports": sum(
            record["routing"]["route"]["final"]["status"] == "supported"
            and record["expected_status"] != "supported"
            for record in records
        ),
    }


async def check(settings):
    sql = await run_benchmark(settings)
    statistics = await statistical_corpus(settings)
    semantics = await semantic_corpus(settings)
    demo, snapshot = await full_review(settings)
    stat_demo, stat_snapshot = await full_review(settings, statistical_cases()[3])
    controls = sql["metrics_with_equivalent_controls"]["combined"]
    accepted = (
        statistics["false_positive_controls"] == 0
        and semantics["false_supports"] == 0
        and controls["false_positives"]
        == sql["metrics_with_equivalent_controls"]["static"]["false_positives"]
    )
    if not accepted:
        raise AssertionError("New tiers increased false positives or false supports on controls")
    return {
        "phase": 5,
        "passed": True,
        "checked_at": datetime.now(UTC).isoformat(),
        "database": "real_postgresql",
        "model_mode": "scripted_http_fixture",
        "live_model_validation": "deferred_by_user",
        "judge_accuracy_measured": False,
        "false_positive_acceptance": (
            "No increase over existing SQL outcome-control alerts; zero alerts on new "
            "safe risk controls and zero scripted semantic false supports"
        ),
        "per_tier": {
            "tier_1": sql["metrics"]["combined"],
            "tier_2": {
                "sql_faults_added": 0,
                "additional_risk_flags": statistics["tier_2_additional_risk_flags"],
                "risk_controls_flagged": statistics["false_positive_controls"],
            },
            "tier_3": {
                "sql_faults_added": 0,
                "fixture_semantic_supports_added": semantics["tier_3_additional_supported"],
                "fixture_semantic_contradictions_added": semantics[
                    "tier_3_additional_contradicted"
                ],
                "fixture_false_supports": semantics["false_supports"],
                "live_accuracy": "unmeasured",
            },
        },
        "sql_mutations": {
            key: sql[key]
            for key in (
                "reference_questions",
                "executed_cases",
                "valid_faulty_cases",
                "equivalent_mutations_excluded_from_rates",
                "metrics",
                "metrics_with_equivalent_controls",
                "per_mutation_type",
                "cases",
            )
        },
        "statistical_risks": statistics,
        "semantic_contracts": semantics,
        "ledger_demo": {
            "analysis": demo.model_dump(mode="json"),
            "review": snapshot.model_dump(mode="json"),
        },
        "statistical_ledger_demo": {
            "analysis": stat_demo.model_dump(mode="json"),
            "review": stat_snapshot.model_dump(mode="json"),
        },
        "final_verdict_totals_in_demo": dict(Counter(verdict.status for verdict in demo.verdicts)),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("docs/phase5-benchmark.json"))
    args = parser.parse_args(argv)
    configure_logging("WARNING")
    report = asyncio.run(check(get_settings()))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("passed", "model_mode", "per_tier")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
