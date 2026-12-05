"""Tier 1 mutation benchmark: real PostgreSQL, explicitly scripted re-derivation."""

import argparse
import asyncio
import json
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx

from app.agents.rederive import Rederiver
from app.config import Settings, get_settings
from app.datasets import get_dataset
from app.logging import configure_logging, run_context
from app.models import QueryRecord
from app.providers import ChatCompletionProvider
from app.sandbox.executor import SandboxedExecutor
from app.schema import SchemaInspector
from app.verify.compare import compare_results
from app.verify.intent import check_question_contract
from app.verify.lint import lint_sql
from app.verify.sanity import check_result
from app.verify.tier1 import Tier1Verifier, assess_query
from bench.mutations import mutate
from bench.references import Reference, references


def fixture_provider(settings: Settings, reference: Reference) -> ChatCompletionProvider:
    def respond(request):
        payload = json.loads(request.content)
        context = json.loads(payload["messages"][-1]["content"])
        if set(context) != {"question", "schema"} or context["question"] != reference.question:
            raise AssertionError("Re-derivation fixture received unexpected context")
        content = json.dumps({"sql": reference.rederived_sql})
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": {"content": content}}]}
        )

    config = Settings(
        **(
            settings.model_dump()
            | {
                "model_api_key": "scripted-rederiver-not-a-key",
                "model_base_url": "https://provider.invalid/v1",
                "model_name": "reference-fixture",
            }
        )
    )
    return ChatCompletionProvider(config, transport=httpx.MockTransport(respond))


def metrics(rows: list[dict], component: str) -> dict:
    positives = [row for row in rows if row["expected"] == "faulty"]
    negatives = [row for row in rows if row["expected"] == "correct"]
    tp = sum(row["flags"][component] for row in positives)
    fp = sum(row["flags"][component] for row in negatives)
    return {
        "faulty_cases": len(positives),
        "correct_controls": len(negatives),
        "true_positives": tp,
        "false_negatives": len(positives) - tp,
        "false_positives": fp,
        "true_negatives": len(negatives) - fp,
        "catch_rate_percent": round(100 * tp / len(positives), 4) if positives else None,
        "false_positive_rate_percent": round(100 * fp / len(negatives), 4) if negatives else None,
    }


def _oracle(reference, run_id):
    return QueryRecord(
        run_id=run_id,
        role="primary",
        sql="SELECT 0 AS oracle_placeholder",
        result_columns=[f"c{i}" for i in range(len(reference.expected_rows()[0]))],
        result_rows=reference.expected_rows(),
        row_count=len(reference.expected_rows()),
        runtime_ms=0,
    )


def _scored(reference, query, schema, rederived, rules, *, case_id, kind, expected):
    lint = lint_sql(query.sql, schema)
    sanity = check_result(query, rules)
    intent = check_question_contract(reference.question, query.sql, schema)
    assessment = assess_query(
        query,
        schema,
        rederived,
        rules=rules,
        comparison=reference.options(),
        question=reference.question,
    )
    lint_flag = any(f.severity in ("warning", "error") for f in lint)
    sanity_flag = any(f.severity in ("warning", "error") for f in sanity)
    intent_flag = any(f.severity in ("warning", "error") for f in intent)
    return {
        "id": case_id,
        "reference_id": reference.id,
        "mutation_type": kind,
        "expected": expected,
        "flags": {
            "lint": lint_flag,
            "sanity": sanity_flag,
            "question_contract": intent_flag,
            "static_without_question_contract": lint_flag or sanity_flag,
            "static": lint_flag or sanity_flag or intent_flag,
            "rederivation_comparator": assessment.comparison.status == "disagreed",
            "combined": assessment.decision == "flagged",
        },
        "assessment": assessment.model_dump(mode="json"),
        "query": query.model_dump(mode="json"),
    }


async def run_benchmark(settings: Settings) -> dict:
    if settings.analytics_database_url is None:
        raise ValueError("Configure VERITY_ANALYTICS_DATABASE_URL")
    executor = SandboxedExecutor(settings.analytics_database_url)
    inspector = SchemaInspector(settings.analytics_database_url)
    descriptions = {}
    populations = {}
    rows, reference_records = [], []
    for reference in references():
        dataset = get_dataset(reference.dataset)
        if dataset.id not in descriptions:
            descriptions[dataset.id] = await asyncio.to_thread(inspector.inspect, dataset)
        schema = descriptions[dataset.id]
        bound = None
        if reference.population_table:
            key = dataset.id, reference.population_table
            if key not in populations:
                if reference.population_table not in dataset.tables:
                    raise ValueError("Unknown population table")
                query = await asyncio.to_thread(
                    executor.execute,
                    f"SELECT COUNT(*) AS population FROM {reference.population_table}",
                    dataset,
                    uuid4(),
                )
                if query.error:
                    raise AssertionError("Population-bound query failed")
                populations[key] = Decimal(str(query.result_rows[0][0]))
            bound = populations[key]
        rules = reference.rules(bound)
        run_id = uuid4()
        with run_context(run_id):
            baseline = await asyncio.to_thread(executor.execute, reference.sql, dataset, run_id)
            oracle = _oracle(reference, run_id)
            if compare_results(baseline, oracle, reference.options(exact=True)).status != "agreed":
                raise AssertionError(
                    f"Reference does not match its independent ground truth: {reference.id}"
                )
            async with fixture_provider(settings, reference) as provider:
                checked = await Tier1Verifier(Rederiver(provider, executor)).verify(
                    reference.question,
                    dataset,
                    schema,
                    baseline,
                    rules=rules,
                    comparison=reference.options(),
                )
            rederived = checked.rederived
            if (
                rederived is None
                or compare_results(rederived, oracle, reference.options(exact=True)).status
                != "agreed"
            ):
                raise AssertionError(
                    f"Clean re-derivation fixture failed its own ground truth: {reference.id}"
                )
            variants = mutate(reference.sql)
            reference_records.append(
                {
                    "id": reference.id,
                    "question": reference.question,
                    "dataset": reference.dataset,
                    "expected_rows": reference.expected_rows(),
                    "primary_sql": reference.sql,
                    "rederived_query": rederived.model_dump(mode="json"),
                    "generated_mutation_types": sorted({v.kind for v in variants}),
                }
            )
            rows.append(
                _scored(
                    reference,
                    baseline,
                    schema,
                    rederived,
                    rules,
                    case_id=reference.id,
                    kind="none",
                    expected="correct",
                )
            )
            for index, variant in enumerate(variants):
                query = await asyncio.to_thread(executor.execute, variant.sql, dataset, run_id)
                if query.error or query.truncated:
                    raise AssertionError(
                        f"Invalid or unbounded mutation {reference.id}/{variant.kind}: "
                        f"{query.error}"
                    )
                equal = compare_results(query, oracle, reference.options(exact=True))
                if equal.status == "inconclusive":
                    raise AssertionError("Mutation outcome could not be labeled")
                expected = "equivalent" if equal.status == "agreed" else "faulty"
                rows.append(
                    _scored(
                        reference,
                        query,
                        schema,
                        rederived,
                        rules,
                        case_id=f"{reference.id}/{variant.kind}/{index}",
                        kind=variant.kind,
                        expected=expected,
                    )
                )
    components = (
        "lint",
        "sanity",
        "question_contract",
        "static_without_question_contract",
        "static",
        "rederivation_comparator",
        "combined",
    )
    summary = {component: metrics(rows, component) for component in components}
    mutation_types = sorted(
        {row["mutation_type"] for row in rows if row["mutation_type"] != "none"}
    )
    per_mutation = {}
    for kind in mutation_types:
        eligible = {row["reference_id"] for row in rows if row["mutation_type"] == kind}
        subset = [
            row
            for row in rows
            if row["mutation_type"] == kind
            or row["expected"] == "correct"
            and row["reference_id"] in eligible
        ]
        per_mutation[kind] = {component: metrics(subset, component) for component in components}
    equivalent = [row for row in rows if row["expected"] == "equivalent"]
    faulty = [row for row in rows if row["expected"] == "faulty"]
    return {
        "phase": 3,
        "checked_at": datetime.now(UTC).isoformat(),
        "tier": 1,
        "database": "real_postgresql",
        "rederivation_mode": "clean_reference_fixture",
        "live_model_validation": "deferred_by_user",
        "claim_verification": "not_implemented",
        "scope": (
            "Static metrics are model-free; combined metrics use known-correct "
            "re-derivation fixtures, not live LLMs."
        ),
        "reference_questions": len(reference_records),
        "executed_cases": len(rows),
        "valid_faulty_cases": len(faulty),
        "equivalent_mutations_excluded_from_rates": len(equivalent),
        "equivalent_flags": {
            component: sum(row["flags"][component] for row in equivalent)
            for component in components
        },
        "comparison_inconclusive_cases": sum(
            row["assessment"]["comparison"]["status"] == "inconclusive" for row in rows
        ),
        "metrics": summary,
        "metrics_with_equivalent_controls": {
            component: metrics(
                [
                    row | {"expected": "correct"} if row["expected"] == "equivalent" else row
                    for row in rows
                ],
                component,
            )
            for component in components
        },
        "per_mutation_type": per_mutation,
        "per_tier": {"tier_1": summary["combined"]},
        "rederivation_incremental_catches_over_static": sum(
            row["flags"]["combined"] and not row["flags"]["static"] for row in faulty
        ),
        "flag_codes_on_faulty_cases": dict(
            Counter(f["code"] for row in faulty for f in row["assessment"]["findings"])
        ),
        "references": reference_records,
        "cases": rows,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("docs/tier1-benchmark.json"))
    args = parser.parse_args(argv)
    settings = get_settings()
    configure_logging("WARNING")
    report = asyncio.run(run_benchmark(settings))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                key: report[key]
                for key in (
                    "reference_questions",
                    "executed_cases",
                    "valid_faulty_cases",
                    "equivalent_mutations_excluded_from_rates",
                    "metrics",
                )
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
