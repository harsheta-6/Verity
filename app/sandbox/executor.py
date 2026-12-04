"""Capped SELECT execution with transaction-level read-only and timeout limits."""

import json
import logging
import math
from datetime import date, datetime, time
from decimal import Decimal
from time import perf_counter
from uuid import UUID

import psycopg
from pydantic import SecretStr

from app.datasets import Dataset
from app.models import MAX_RESULT_ROWS, QueryRecord, QueryRole
from app.sandbox.guard import SqlRejected, validate_sql

logger = logging.getLogger(__name__)


class ResultLimitError(ValueError):
    pass


def normalize_cell(value):
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ResultLimitError("Non-finite result")
        return str(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if type(value) in (str, int, bool, type(None)):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    raise ResultLimitError("Unsupported result type")


class SandboxedExecutor:
    def __init__(
        self, analytics_url: SecretStr, *, row_limit: int = MAX_RESULT_ROWS, timeout_ms: int = 3_000
    ) -> None:
        if type(row_limit) is not int or not 1 <= row_limit <= MAX_RESULT_ROWS:
            raise ValueError("row_limit must be an integer from 1 to 1000")
        if type(timeout_ms) is not int or not 1 <= timeout_ms <= 3_000:
            raise ValueError("timeout_ms must be an integer from 1 to 3000")
        self._url = analytics_url
        self.row_limit = row_limit
        self.timeout_ms = timeout_ms

    def execute(
        self, sql: str, dataset: Dataset, run_id: UUID, *, role: QueryRole = QueryRole.PRIMARY
    ) -> QueryRecord:
        if not isinstance(sql, str) or not sql.strip():
            raise ValueError("Query records require non-blank SQL")
        started = perf_counter()
        executed_sql = None
        error = None
        logger.info("query.started")
        try:
            validated = validate_sql(sql, dataset)
            executed_sql = (
                f'SELECT * FROM ({validated}) AS "_verity_result" LIMIT {self.row_limit + 1}'
            )
            with psycopg.connect(self._url.get_secret_value(), connect_timeout=5) as connection:
                connection.execute("SET TRANSACTION READ ONLY")
                connection.execute(f"SET LOCAL statement_timeout = '{self.timeout_ms}ms'")
                connection.execute("SET LOCAL lock_timeout = '1s'")
                connection.execute("SET LOCAL timezone = 'UTC'")
                connection.execute("SET LOCAL search_path = pg_catalog")
                identity = connection.execute("""
                    SELECT current_user, rolsuper, rolcreatedb, rolcreaterole, rolbypassrls
                    FROM pg_roles WHERE rolname = current_user
                """).fetchone()
                if identity[0] != "verity_analytics" or any(identity[1:]):
                    raise ResultLimitError("Unsafe database role")
                with connection.cursor() as cursor:
                    cursor.execute(executed_sql, prepare=False)
                    columns = [column.name for column in cursor.description]
                    if len(columns) > 100:
                        raise ResultLimitError("Too many result columns")
                    fetched = cursor.fetchmany(self.row_limit + 1)
            stored = []
            total_bytes = 0
            for row in fetched[: self.row_limit]:
                normalized = [normalize_cell(value) for value in row]
                for value in normalized:
                    if isinstance(value, str) and len(value.encode("utf-8")) > 65_536:
                        raise ResultLimitError("Result cell too large")
                total_bytes += len(json.dumps(normalized, ensure_ascii=False).encode("utf-8"))
                if total_bytes > 1_048_576:
                    raise ResultLimitError("Result payload too large")
                stored.append(normalized)
            record = QueryRecord(
                run_id=run_id,
                role=role,
                sql=sql,
                executed_sql=executed_sql,
                result_columns=columns,
                result_rows=stored,
                row_count=len(fetched),
                runtime_ms=(perf_counter() - started) * 1000,
                truncated=len(fetched) > self.row_limit,
            )
            logger.info("query.completed")
            return record
        except SqlRejected as exc:
            error = f"sql_rejected: {exc}"
        except psycopg.errors.QueryCanceled:
            error = "query_timeout: statement exceeded its time limit"
        except psycopg.OperationalError:
            error = "database_unavailable: analytics connection failed"
        except psycopg.Error as exc:
            error = f"query_failed: PostgreSQL SQLSTATE {exc.sqlstate or 'unknown'}"
        except (ResultLimitError, ValueError, TypeError, OverflowError):
            error = "result_rejected: unsafe role, unsupported value, or result size limit"
        logger.warning("query.failed")
        return QueryRecord(
            run_id=run_id,
            role=role,
            sql=sql,
            executed_sql=executed_sql,
            row_count=0,
            runtime_ms=(perf_counter() - started) * 1000,
            error=error,
        )
