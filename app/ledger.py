from hashlib import sha256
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
        query = QueryRecord.model_validate(query.model_dump())
        try:
            with self._connect() as connection:
                run = connection.execute(
                    "SELECT status FROM verity.runs WHERE id=%s FOR UPDATE", (query.run_id,)
                ).fetchone()
                if run != ("running",):
                    raise LedgerError("Query records require a running parent")
                self._insert_query(connection, query)
        except psycopg.Error:
            raise LedgerError("Query record could not be saved") from None

    @staticmethod
    def _insert_query(connection: psycopg.Connection, query: QueryRecord) -> None:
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

    def save_verification_query(self, query: QueryRecord) -> None:
        query = QueryRecord.model_validate(query.model_dump())
        if query.role not in ("rederived", "statistical"):
            raise LedgerError("Only verifier query roles can be recorded after analysis")
        try:
            with self._connect() as connection:
                run = connection.execute(
                    "SELECT status, verification_status FROM verity.runs WHERE id=%s FOR UPDATE",
                    (query.run_id,),
                ).fetchone()
                if run != ("completed", "not_run"):
                    raise LedgerError("Verifier evidence requires a completed unreviewed analysis")
                self._require_active_retry(connection, query.run_id)
                self._insert_query(connection, query)
        except psycopg.Error:
            raise LedgerError("Verification query could not be recorded") from None

    @staticmethod
    def _require_active_retry(connection, run_id):
        parent = connection.execute(
            "SELECT s.status FROM verity.retry_sessions s JOIN verity.retry_attempts a "
            "ON a.session_id=s.id WHERE a.run_id=%s",
            (run_id,),
        ).fetchone()
        if parent is not None and parent != ("running",):
            raise LedgerError("Closed retry attempts cannot accept further evidence or reviews")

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
                        "SELECT * FROM verity.runs WHERE id=%s FOR SHARE", (run_id,)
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
                    claims, verdicts, review_error = [], [], None
                    if row["verification_status"] != "not_run":
                        claims = [
                            item["record"]
                            for item in cursor.execute(
                                "SELECT record FROM verity.claims "
                                "WHERE run_id=%s ORDER BY position",
                                (run_id,),
                            ).fetchall()
                        ]
                        verdicts = [
                            item["record"]
                            for item in cursor.execute(
                                """
                            SELECT v.record FROM verity.verdicts v
                            JOIN verity.claims c ON c.id=v.claim_id
                            WHERE v.run_id=%s ORDER BY c.position
                        """,
                                (run_id,),
                            ).fetchall()
                        ]
                        review_error = cursor.execute(
                            "SELECT error FROM verity.claim_reviews WHERE run_id=%s", (run_id,)
                        ).fetchone()["error"]
        except psycopg.Error:
            raise LedgerError("Saved analysis could not be read") from None
        return AnalysisResult(
            run=Run.model_validate({field: row[field] for field in Run.model_fields}),
            queries=[QueryRecord.model_validate(query) for query in queries],
            narrative=row["narrative"],
            error=row["error"],
            provider_mode=row["provider_mode"],
            verification_status=row["verification_status"],
            claims=claims,
            verdicts=verdicts,
            claim_review_error=review_error,
        )

    def get_review(self, run_id: UUID):
        from app.claims.contracts import ClaimReview

        analysis = self.get(run_id)
        if analysis is None or analysis.verification_status == "not_run":
            return None
        try:
            with self._connect() as connection:
                with connection.cursor(row_factory=dict_row) as cursor:
                    row = cursor.execute(
                        "SELECT * FROM verity.claim_reviews WHERE run_id=%s", (run_id,)
                    ).fetchone()
        except psycopg.Error:
            raise LedgerError("Claim review could not be read") from None
        row["routes"] = row.pop("routing")
        return ClaimReview(
            **row,
            claims=analysis.claims,
            verdicts=analysis.verdicts,
            rederived=next(
                (
                    query
                    for query in analysis.queries
                    if row["assessment"]
                    and str(query.id) == row["assessment"]["rederived_query_id"]
                ),
                None,
            ),
            statistical_queries=[
                query for query in analysis.queries if query.role == "statistical"
            ],
        )

    def save_review(self, review) -> None:
        from app.agents.extractor import audit_coverage
        from app.claims.contracts import ClaimReview

        review = ClaimReview.model_validate(review.model_dump())
        try:
            with self._connect() as connection:
                run = connection.execute(
                    """
                    SELECT status, narrative, verification_status, provider_mode
                    FROM verity.runs WHERE id=%s FOR UPDATE
                """,
                    (review.run_id,),
                ).fetchone()
                if run is None or run[0] != "completed" or run[2] != "not_run":
                    raise LedgerError("Claim reviews require an unreviewed completed analysis")
                self._require_active_retry(connection, review.run_id)
                if run[3] != review.extraction_mode:
                    raise LedgerError("Review provider mode differs from its analysis")
                if sha256(run[1]["text"].encode()).hexdigest() != review.narrative_sha256:
                    raise LedgerError("Narrative changed since claim extraction")
                audit_coverage(run[1]["text"], review.claims)
                records = (
                    connection.cursor(row_factory=dict_row)
                    .execute(
                        """
                    SELECT id, run_id, role, sql, executed_sql, result_columns, result_rows,
                           row_count, runtime_ms, error, truncated FROM verity.query_records
                    WHERE run_id=%s
                """,
                        (review.run_id,),
                    )
                    .fetchall()
                )
                by_id = {row["id"]: QueryRecord.model_validate(row) for row in records}
                if (
                    review.primary_query_id not in by_id
                    or by_id[review.primary_query_id].role != "primary"
                ):
                    raise LedgerError("Primary query does not belong to this run")
                evidence_queries = [*review.statistical_queries]
                if review.rederived is not None:
                    evidence_queries.insert(0, review.rederived)
                for query in evidence_queries:
                    query = QueryRecord.model_validate(query.model_dump())
                    if query.id in by_id:
                        if by_id[query.id] != query:
                            raise LedgerError("Previously recorded verifier evidence cannot change")
                    else:
                        self._insert_query(connection, query)
                        by_id[query.id] = query
                for claim in review.claims:
                    for cell in claim.referenced_cells:
                        source = by_id[claim.linked_query]
                        if cell.row_index >= len(source.result_rows) or cell.column_index >= len(
                            source.result_columns
                        ):
                            raise LedgerError("Claim references an unavailable cell")
                traced_verdicts = [
                    verdict
                    for route in review.routes
                    for verdict in (route.mechanical, route.judge)
                    if verdict is not None
                ]
                records_to_check = [*review.verdicts, *traced_verdicts]
                records_to_check += [
                    finding
                    for route in review.routes
                    for item in route.statistics
                    for finding in item.findings
                ]
                for record in records_to_check:
                    for reference in record.evidence_refs:
                        if reference.query_id not in by_id:
                            raise LedgerError("Verdict evidence belongs to another run")
                        source = by_id[reference.query_id]
                        if reference.cell is not None and (
                            reference.cell.row_index >= len(source.result_rows)
                            or reference.cell.column_index >= len(source.result_columns)
                        ):
                            raise LedgerError("Verdict references an unavailable cell")
                        if getattr(record, "status", None) == "supported" and (
                            source.error or source.truncated
                        ):
                            raise LedgerError("Failed query evidence cannot support a verdict")
                connection.execute(
                    """
                    INSERT INTO verity.claim_reviews
                    (run_id,primary_query_id,narrative_sha256,extraction_mode,status,assessment,error,routing)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                """,
                    (
                        review.run_id,
                        review.primary_query_id,
                        review.narrative_sha256,
                        review.extraction_mode,
                        review.status,
                        None
                        if review.assessment is None
                        else Jsonb(review.assessment.model_dump(mode="json")),
                        review.error,
                        Jsonb([route.model_dump(mode="json") for route in review.routes]),
                    ),
                )
                for position, (claim, verdict) in enumerate(
                    zip(review.claims, review.verdicts, strict=True)
                ):
                    connection.execute(
                        "INSERT INTO verity.claims VALUES (%s,%s,%s,%s,%s)",
                        (
                            claim.id,
                            review.run_id,
                            claim.linked_query,
                            position,
                            Jsonb(claim.model_dump(mode="json")),
                        ),
                    )
                    connection.execute(
                        "INSERT INTO verity.verdicts VALUES (%s,%s,%s)",
                        (claim.id, review.run_id, Jsonb(verdict.model_dump(mode="json"))),
                    )
                connection.execute(
                    "UPDATE verity.runs SET verification_status=%s WHERE id=%s",
                    (
                        "claim_checks_failed"
                        if review.status == "failed"
                        else "routed_claims_checked"
                        if review.routes
                        else "mechanical_claims_checked",
                        review.run_id,
                    ),
                )
        except psycopg.Error:
            raise LedgerError("Claim review could not be saved atomically") from None
