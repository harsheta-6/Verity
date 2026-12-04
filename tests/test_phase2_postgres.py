"""Real PostgreSQL schema, executor, and ledger boundary checks."""

import asyncio
import json
from uuid import uuid4

import psycopg
import pytest

from app.__main__ import main
from app.config import Settings, get_settings
from app.datasets import get_dataset
from app.ledger import Ledger, LedgerError
from app.models import QueryRecord, Run
from app.sandbox.executor import SandboxedExecutor
from app.schema import SchemaInspector
from bench.check_phase2 import check

pytestmark = pytest.mark.postgres
SYNTHETIC = get_dataset("synthetic_ecommerce")


@pytest.fixture(scope="module")
def settings(request):
    if not request.config.getoption("--postgres"):
        pytest.skip("Use --postgres for real database integration")
    settings = Settings()
    assert settings.database_url is not None and settings.analytics_database_url is not None
    Ledger(settings.database_url).initialize()
    return settings


def test_ten_fixtures_and_thirteen_rejections_persist_end_to_end(settings):
    report = asyncio.run(check(settings))
    assert len(report["analyses"]) == 10
    assert len(report["rejected_sql"]) == 13
    assert report["model_mode"] == "fixture"
    assert report["verification_status"] == "not_run"


def test_schema_metadata_contains_real_keys_and_no_ground_truth_values(settings):
    schema = SchemaInspector(settings.analytics_database_url).inspect(SYNTHETIC)
    assert len(schema.tables) == 6
    tables = {table.name: table for table in schema.tables}
    assert tables["orders"].primary_key == ["id"]
    assert any(
        key.columns == ["order_item_id", "order_id"] and key.target_table == "order_items"
        for key in tables["refunds"].foreign_keys
    )
    prompt = schema.prompt_text()
    assert "9840000" not in prompt
    assert "expected_rows" not in prompt
    public = SchemaInspector(settings.analytics_database_url).inspect(
        get_dataset("uci_bank_marketing")
    )
    assert [table.name for table in public.tables] == ["contacts"]


def test_executor_caps_rows_and_preserves_the_actual_executed_sql(settings):
    query = SandboxedExecutor(settings.analytics_database_url, row_limit=5).execute(
        "SELECT id FROM order_items ORDER BY id", SYNTHETIC, uuid4()
    )
    assert query.error is None
    assert query.result_rows == [[1], [2], [3], [4], [5]]
    assert query.row_count == 6 and query.truncated is True
    assert query.executed_sql.endswith("LIMIT 6")
    assert "analytics_synthetic.order_items" in query.executed_sql
    assert query.sql == "SELECT id FROM order_items ORDER BY id"


def test_executor_enforces_its_timeout_on_a_valid_but_expensive_select(settings):
    query = SandboxedExecutor(settings.analytics_database_url, timeout_ms=50).execute(
        "SELECT COUNT(*) FROM order_items a CROSS JOIN order_items b CROSS JOIN order_items c",
        SYNTHETIC,
        uuid4(),
    )
    assert query.error.startswith("query_timeout:")
    assert query.result_rows == []


def test_empty_results_keep_columns_and_query_errors_are_sanitized(settings):
    executor = SandboxedExecutor(settings.analytics_database_url)
    empty = executor.execute("SELECT id FROM orders WHERE FALSE", SYNTHETIC, uuid4())
    assert empty.error is None and empty.result_columns == ["id"] and empty.result_rows == []
    failed = executor.execute("SELECT sensitive_undefined_column FROM orders", SYNTHETIC, uuid4())
    assert failed.error == "query_failed: PostgreSQL SQLSTATE 42703"
    assert "sensitive_undefined_column" not in failed.error


def test_nonfinite_results_and_large_cells_are_not_sent_to_narratives(settings):
    executor = SandboxedExecutor(settings.analytics_database_url)
    nonfinite = executor.execute("SELECT CAST('NaN' AS NUMERIC)", SYNTHETIC, uuid4())
    assert nonfinite.error.startswith("result_rejected:")
    big_sql = (
        "SELECT " + " || ".join(["x"] * 15) + " AS big FROM (SELECT '" + "a" * 5000 + "' AS x) t"
    )
    big = executor.execute(big_sql, SYNTHETIC, uuid4())
    assert big.error.startswith("result_rejected:")
    assert big.result_rows == []


def test_executor_refuses_a_state_writer_even_when_the_query_would_be_read_only(settings):
    query = SandboxedExecutor(settings.database_url).execute("SELECT 1", SYNTHETIC, uuid4())
    assert query.error.startswith("result_rejected:")


def test_analytics_cannot_read_new_run_or_query_tables(settings):
    for table in ("runs", "query_records"):
        with psycopg.connect(settings.analytics_database_url.get_secret_value()) as connection:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute(f"SELECT * FROM verity.{table}")


def test_ledger_blocks_invalid_transitions_and_queries_without_a_running_parent(settings):
    ledger = Ledger(settings.database_url)
    run = Run(question="Ledger transition fixture", dataset=SYNTHETIC.id)
    ledger.create(run, provider_mode="fixture")
    query = QueryRecord(
        run_id=run.id,
        role="primary",
        sql="SELECT 1",
        result_columns=["v"],
        result_rows=[[1]],
        row_count=1,
        runtime_ms=1,
    )
    with pytest.raises(LedgerError):
        ledger.save_query(query)
    with pytest.raises(LedgerError):
        ledger.finish(run.id, error="not_started")
    ledger.start(run.id)
    ledger.save_query(query)
    ledger.finish(run.id, error="expected_fixture_failure")
    with pytest.raises(LedgerError):
        ledger.start(run.id)
    with pytest.raises(LedgerError):
        ledger.save_query(query)
    assert ledger.get(run.id).run.status == "failed"


def test_cli_analysis_and_show_run_return_the_same_persisted_data(settings, capsys):
    get_settings.cache_clear()
    assert main(["analyze", "--fixture-case", "customer_count"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["provider_mode"] == "fixture"
    assert result["verification_status"] == "not_run"
    assert main(["show-run", result["run"]["id"]]) == 0
    assert json.loads(capsys.readouterr().out) == result
    assert main(["show-run", str(uuid4())]) == 1
    assert json.loads(capsys.readouterr().out)["error"] == "run_not_found"
    get_settings.cache_clear()
