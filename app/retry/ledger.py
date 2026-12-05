import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from app.ledger import Ledger, LedgerError
from app.models import Run
from app.retry.feedback import build_feedback
from app.retry.models import (
    RetryAttempt,
    RetryResult,
    RetrySession,
    VerifierFeedback,
    fully_supported,
)


class RetryLedger:
    def __init__(self, state: Ledger):
        self.state = state

    def create(self, session: RetrySession):
        session = RetrySession.model_validate(session.model_dump())
        if (
            session.status != "running"
            or session.final_run_id is not None
            or session.error is not None
        ):
            raise LedgerError("A retry session must start without a result or error")
        try:
            with self.state._connect() as connection:
                connection.execute(
                    "INSERT INTO verity.retry_sessions "
                    "(id,question,dataset,provider_mode,max_retries,status,created_at) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s)",
                    (
                        session.id,
                        session.question,
                        session.dataset,
                        session.provider_mode,
                        session.max_retries,
                        session.status,
                        session.created_at,
                    ),
                )
        except psycopg.Error:
            raise LedgerError("Retry session could not be saved") from None

    def add_attempt(self, session_id, index, run: Run, feedback: VerifierFeedback | None):
        run = Run.model_validate(run.model_dump())
        feedback = VerifierFeedback.model_validate(feedback.model_dump()) if feedback else None
        if type(index) is not int or run.status != "pending":
            raise LedgerError("An attempt needs an integer position and pending run")
        try:
            with self.state._connect() as connection:
                row = (
                    connection.cursor(row_factory=dict_row)
                    .execute(
                        "SELECT * FROM verity.retry_sessions WHERE id=%s FOR UPDATE", (session_id,)
                    )
                    .fetchone()
                )
                if row is None or row["status"] != "running":
                    raise LedgerError("Attempts require an active retry session")
                session = RetrySession.model_validate(row)
                previous = connection.execute(
                    "SELECT run_id FROM verity.retry_attempts WHERE session_id=%s "
                    "ORDER BY attempt_index",
                    (session_id,),
                ).fetchall()
                if index != len(previous) or not 0 <= index <= session.max_retries:
                    raise LedgerError(
                        "Attempt position is duplicate, out of order or beyond budget"
                    )
                if run.question != session.question or run.dataset != session.dataset:
                    raise LedgerError("Retries must retain the original question and dataset")
                if not previous:
                    if feedback is not None:
                        raise LedgerError("An initial attempt cannot have retry feedback")
                else:
                    connection.execute(
                        "SELECT id FROM verity.runs WHERE id=%s FOR SHARE", (previous[-1][0],)
                    )
                    analysis = self.state.get(previous[-1][0])
                    review = self.state.get_review(previous[-1][0])
                    if analysis.run.status not in ("completed", "failed") or (
                        analysis.run.status == "completed" and review is None
                    ):
                        raise LedgerError("The previous attempt has not finished verification")
                    if fully_supported(analysis, review):
                        raise LedgerError("A supported attempt must not be retried")
                    if feedback != build_feedback(analysis, review):
                        raise LedgerError("Retry feedback must match the preceding saved attempt")
                connection.execute(
                    "INSERT INTO verity.runs (id,question,dataset,status,created_at,provider_mode) "
                    "VALUES (%s,%s,%s,%s,%s,%s)",
                    (
                        run.id,
                        run.question,
                        run.dataset,
                        run.status,
                        run.created_at,
                        session.provider_mode,
                    ),
                )
                connection.execute(
                    "INSERT INTO verity.retry_attempts VALUES (%s,%s,%s,%s)",
                    (
                        session_id,
                        index,
                        run.id,
                        Jsonb(feedback.model_dump(mode="json")) if feedback else None,
                    ),
                )
        except psycopg.Error:
            raise LedgerError("Retry attempt could not be reserved atomically") from None

    def abort_active(self, session_id, error):
        try:
            with self.state._connect() as connection:
                connection.execute(
                    "SELECT id FROM verity.retry_sessions WHERE id=%s FOR UPDATE", (session_id,)
                )
                connection.execute(
                    "UPDATE verity.runs SET status='failed', error=%s WHERE id IN "
                    "(SELECT run_id FROM verity.retry_attempts WHERE session_id=%s) "
                    "AND status IN ('pending','running')",
                    (error, session_id),
                )
        except psycopg.Error:
            raise LedgerError("Active retry attempt could not be terminated") from None

    def finish(self, session_id, status, *, error=None):
        if status not in ("succeeded", "exhausted", "failed", "cancelled"):
            raise LedgerError("Invalid terminal retry status")
        try:
            with self.state._connect() as connection:
                row = (
                    connection.cursor(row_factory=dict_row)
                    .execute(
                        "SELECT * FROM verity.retry_sessions WHERE id=%s FOR UPDATE", (session_id,)
                    )
                    .fetchone()
                )
                if row is None or row["status"] != "running":
                    raise LedgerError("Only a running retry session can finish")
                result = self._read(connection, row)
                final_run_id = result.attempts[-1].analysis.run.id if result.attempts else None
                session = RetrySession.model_validate(
                    row | {"status": status, "error": error, "final_run_id": final_run_id}
                )
                RetryResult(session=session, attempts=result.attempts)
                connection.execute(
                    "UPDATE verity.retry_sessions SET status=%s,final_run_id=%s,error=%s "
                    "WHERE id=%s",
                    (status, final_run_id, error, session_id),
                )
        except psycopg.Error:
            raise LedgerError("Retry session could not be finished") from None

    def get(self, session_id):
        try:
            with self.state._connect() as connection:
                row = (
                    connection.cursor(row_factory=dict_row)
                    .execute(
                        "SELECT * FROM verity.retry_sessions WHERE id=%s FOR SHARE", (session_id,)
                    )
                    .fetchone()
                )
                if row is None:
                    return None
                return self._read(connection, row)
        except psycopg.Error:
            raise LedgerError("Retry history could not be read") from None

    def _read(self, connection, row):
        records = connection.execute(
            "SELECT attempt_index,run_id,input_feedback FROM verity.retry_attempts "
            "WHERE session_id=%s ORDER BY attempt_index",
            (row["id"],),
        ).fetchall()
        attempts = []
        for index, run_id, feedback in records:
            connection.execute("SELECT id FROM verity.runs WHERE id=%s FOR SHARE", (run_id,))
            attempts.append(
                RetryAttempt(
                    index=index,
                    analysis=self.state.get(run_id),
                    review=self.state.get_review(run_id),
                    input_feedback=feedback,
                )
            )
        return RetryResult(session=RetrySession.model_validate(row), attempts=attempts)
