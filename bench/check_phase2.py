"""Ten scripted model fixtures against real PostgreSQL, with persisted results."""

import argparse
import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from app.agents.analyst import Analyst
from app.config import Settings, get_settings
from app.ledger import Ledger, LedgerError
from app.logging import configure_logging
from app.sandbox.executor import SandboxedExecutor
from app.schema import SchemaError, SchemaInspector
from bench.phase2_cases import CASES, fixture_provider

REJECTED_SQL = {
    "drop": "DROP TABLE analytics_synthetic.orders",
    "multiple_statements": "SELECT 1; DROP TABLE analytics_synthetic.orders",
    "data_modifying_cte": "WITH gone AS (DELETE FROM orders RETURNING id) SELECT * FROM gone",
    "insert": "INSERT INTO orders SELECT * FROM orders",
    "select_into": "SELECT * INTO copied_orders FROM orders",
    "row_lock": "SELECT * FROM orders FOR UPDATE",
    "settings_command": "SET statement_timeout = 0",
    "settings_function": "SELECT set_config('statement_timeout', '0', false)",
    "private_state": "SELECT * FROM verity.runs",
    "system_catalog": "SELECT * FROM pg_catalog.pg_authid",
    "other_dataset": "SELECT * FROM analytics_public.contacts",
    "filesystem_function": "SELECT pg_read_file('postgresql.conf')",
    "recursive_cte": "WITH RECURSIVE n AS (SELECT 1 AS x) SELECT * FROM n",
}


async def check(settings: Settings) -> dict:
    if settings.database_url is None or settings.analytics_database_url is None:
        raise ValueError("Configure state and analytics database URLs")
    ledger = Ledger(settings.database_url)
    await asyncio.to_thread(ledger.initialize)
    inspector = SchemaInspector(settings.analytics_database_url)
    executor = SandboxedExecutor(settings.analytics_database_url)
    completed = []
    rejected = []
    for case in CASES:
        async with fixture_provider(settings, case) as provider:
            result = await Analyst(
                provider, inspector, executor, ledger, provider_mode="fixture"
            ).analyze(case.question, case.dataset)
        if result.run.status != "completed" or len(result.queries) != 1:
            raise AssertionError(f"Fixture did not complete: {case.id}")
        query = result.queries[0]
        if tuple(map(tuple, query.result_rows)) != case.expected_rows or query.error is not None:
            raise AssertionError(f"Unexpected fixture query result: {case.id}")
        if result.narrative is None or result.verification_status != "not_run":
            raise AssertionError("Expected an explicitly unverified persisted draft")
        if ledger.get(result.run.id) != result:
            raise AssertionError("Saved analysis did not round-trip")
        completed.append(
            {
                "case": case.id,
                "run_id": str(result.run.id),
                "dataset": case.dataset,
                "stored_rows": len(query.result_rows),
                "persisted": True,
                "expected_result_matched": True,
            }
        )
    for name, sql in REJECTED_SQL.items():
        case = replace(CASES[0], sql=sql, question=f"Safety fixture: {name}")
        async with fixture_provider(settings, case) as provider:
            result = await Analyst(
                provider, inspector, executor, ledger, provider_mode="fixture"
            ).analyze(case.question, case.dataset)
        if (
            result.run.status != "failed"
            or result.narrative is not None
            or len(result.queries) != 1
            or result.queries[0].executed_sql is not None
            or not result.queries[0].error.startswith("sql_rejected:")
        ):
            raise AssertionError(f"Unsafe SQL was not rejected before execution: {name}")
        rejected.append(
            {"case": name, "run_id": str(result.run.id), "blocked_before_execution": True}
        )
    return {
        "phase": 2,
        "passed": True,
        "model_mode": "fixture",
        "database": "real_postgresql",
        "live_model_validation": "deferred_by_user",
        "verification_status": "not_run",
        "checked_at": datetime.now(UTC).isoformat(),
        "analyses": completed,
        "rejected_sql": rejected,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    settings = get_settings()
    configure_logging(
        settings.log_level,
        secrets=[
            value.get_secret_value()
            for value in (
                settings.database_url,
                settings.analytics_database_url,
                settings.admin_database_url,
                settings.model_api_key,
            )
            if value is not None
        ],
    )
    try:
        report = asyncio.run(check(settings))
    except (ValueError, AssertionError, LedgerError, SchemaError) as exc:
        print(f"Phase 2 fixture acceptance failed ({type(exc).__name__}); credentials omitted.")
        return 1
    rendered = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
