"""State-writer persistence, isolated from the analytics credential."""

from importlib.resources import files
from uuid import UUID

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import SecretStr

from app.models import AnalysisResult, NarrativeDraft, QueryRecord, Run, RunStatus


class LedgerError(RuntimeError):
    pass


class Ledger:
    def __init__(self, state_url: SecretStr) -> None:
        self._url = state_url

    def _connect(self):
        connection = psycopg.connect(self._url.get_secret_value(), connect_timeout=5)
        try:
            valid_role = connection.execute("SELECT current_user").fetchone()[0] == "verity_owner"
        except BaseException:
            connection.close()
            raise
        if not valid_role:
            connection.close()
            raise LedgerError("State storage requires the state-writer login")
        return connection

    def initialize(self) -> None:
        try:
            with self._connect() as connection:
                connection.execute(files("app").joinpath("state_schema.sql").read_text("utf-8"))
        except psycopg.Error:
            raise LedgerError("State storage initialization failed") from None

    def create(self, run: Run, *, provider_mode: str) -> None:
        if run.status != RunStatus.PENDING or provider_mode not in ("fixture", "live"):
            raise ValueError("A new run must be pending and identify its provider mode")
        try:
            with self._connect() as connection:
                connection.execute(
                    """
                    INSERT INTO verity.runs
                    (id, question, dataset, status, created_at, provider_mode)
                    VALUES (%s,%s,%s,%s,%s,%s)
                """,
                    (run.id, run.question, run.dataset, run.status, run.created_at, provider_mode),
                )
        except psycopg.Error:
            raise LedgerError("Run could not be saved") from None

    def start(self, run_id: UUID) -> None:
        try:
            with self._connect() as connection:
                changed = connection.execute(
                    """
                    UPDATE verity.runs SET status='running' WHERE id=%s AND status='pending'
                """,
                    (run_id,),
                ).rowcount
                if changed != 1:
                    raise LedgerError("Only a pending run can start")
        except psycopg.Error:
            raise LedgerError("Run could not be started") from None

    def save_query(self, query: QueryRecord) -> None:
        # Revalidate rather than trusting a mutated model instance.
        query = QueryRecord.model_validate(query.model_dump())
        try:
            with self._connect() as connection:
                run = connection.execute(
                    "SELECT status FROM verity.runs WHERE id=%s FOR UPDATE", (query.run_id,)
                ).fetchone()
                if run != ("running",):
                    raise LedgerError("Query records require a running parent")
                connection.execute(
                    """
                    INSERT INTO verity.query_records
                    (id, run_id, role, sql, executed_sql, result_columns, result_rows,
                     row_count, runtime_ms, error, truncated)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """,
                    (
                        query.id,
                        query.run_id,
                        query.role,
                        query.sql,
                        query.executed_sql,
                        Jsonb(query.result_columns),
                        Jsonb(query.result_rows),
                        query.row_count,
                        query.runtime_ms,
                        query.error,
                        query.truncated,
                    ),
                )
        except psycopg.Error:
            raise LedgerError("Query record could not be saved") from None

    def finish(
        self, run_id: UUID, *, narrative: NarrativeDraft | None = None, error: str | None = None
    ) -> None:
        if (narrative is None) == (error is None):
            raise ValueError("Finish requires exactly one narrative or error")
        if error is not None and not error.strip():
            raise ValueError("Failure reason must not be blank")
        narrative_json = None
        if narrative is not None:
            narrative = NarrativeDraft.model_validate(narrative.model_dump())
            narrative_json = Jsonb(narrative.model_dump(mode="json"))
        try:
            with self._connect() as connection:
                changed = connection.execute(
                    """
                    UPDATE verity.runs SET status=%s, narrative=%s, error=%s
                    WHERE id=%s AND status='running'
                """,
                    ("failed" if error is not None else "completed", narrative_json, error, run_id),
                ).rowcount
                if changed != 1:
                    raise LedgerError("Only a running run can finish")
        except psycopg.Error:
            raise LedgerError("Run completion could not be saved") from None

    def get(self, run_id: UUID) -> AnalysisResult | None:
        try:
            with self._connect() as connection:
                with connection.cursor(row_factory=dict_row) as cursor:
                    row = cursor.execute(
                        "SELECT * FROM verity.runs WHERE id=%s", (run_id,)
                    ).fetchone()
                    if row is None:
                        return None
                    queries = cursor.execute(
                        """
                        SELECT id, run_id, role, sql, executed_sql, result_columns, result_rows,
                               row_count, runtime_ms, error, truncated
                        FROM verity.query_records WHERE run_id=%s ORDER BY recorded_at, id
                    """,
                        (run_id,),
                    ).fetchall()
        except psycopg.Error:
            raise LedgerError("Saved analysis could not be read") from None
        return AnalysisResult(
            run=Run.model_validate({field: row[field] for field in Run.model_fields}),
            queries=[QueryRecord.model_validate(query) for query in queries],
            narrative=row["narrative"],
            error=row["error"],
            provider_mode=row["provider_mode"],
            verification_status=row["verification_status"],
        )
