import psycopg
from psycopg.types.json import Jsonb

from app.api.models import JobRecord, ProgressEvent
from app.ledger import LedgerError

TERMINAL = {"completed", "failed", "cancelled"}
SERVER_LOCK = 766204091
DEMO_SEED_VERSION = 1


class JobStore:
    def __init__(self, ledger):
        self.ledger = ledger

    def seed_job_id(self, version):
        try:
            with self.ledger._connect() as connection:
                row = connection.execute(
                    "SELECT job_id FROM verity.demo_seeds WHERE version=%s", (version,)
                ).fetchone()
                return row[0] if row else None
        except psycopg.Error:
            raise LedgerError("Saved demo metadata could not be read") from None

    def create(self, job):
        if job.status != "queued" or job.error is not None:
            raise LedgerError("A job must start queued")
        try:
            with self.ledger._connect() as connection:
                connection.execute(
                    "INSERT INTO verity.api_jobs VALUES (%s,%s,%s)",
                    (job.id, Jsonb(job.model_dump(mode="json")), job.created_at),
                )
                self._event(connection, job.id, "queued", "Analysis queued")
        except psycopg.Error:
            raise LedgerError("Job could not be queued") from None

    @staticmethod
    def _event(connection, job_id, stage, message, run_id=None):
        position = connection.execute(
            "SELECT COALESCE(MAX(sequence),0)+1 FROM verity.api_events WHERE job_id=%s",
            (job_id,),
        ).fetchone()[0]
        if position > 1000:
            raise LedgerError("Progress event limit reached")
        event = ProgressEvent(sequence=position, stage=stage, message=message, run_id=run_id)
        connection.execute(
            "INSERT INTO verity.api_events VALUES (%s,%s,%s)",
            (job_id, position, Jsonb(event.model_dump(mode="json"))),
        )

    def append(self, job_id, stage, message, run_id=None):
        try:
            with self.ledger._connect() as connection:
                row = connection.execute(
                    "SELECT record FROM verity.api_jobs WHERE id=%s FOR UPDATE", (job_id,)
                ).fetchone()
                if row is None or row[0]["status"] in TERMINAL:
                    raise LedgerError("Progress requires an active job")
                self._event(connection, job_id, stage, message, run_id)
        except psycopg.Error:
            raise LedgerError("Progress could not be saved") from None

    def transition(self, job_id, status, *, error=None):
        if status not in {"running", *TERMINAL}:
            raise LedgerError("Invalid job status")
        try:
            with self.ledger._connect() as connection:
                row = connection.execute(
                    "SELECT record FROM verity.api_jobs WHERE id=%s FOR UPDATE", (job_id,)
                ).fetchone()
                if row is None or row[0]["status"] in TERMINAL:
                    raise LedgerError("Only an active job can transition")
                job = JobRecord.model_validate(row[0])
                if status == "running" and job.status != "queued":
                    raise LedgerError("Only a queued job can start")
                job.status, job.error = status, error
                connection.execute(
                    "UPDATE verity.api_jobs SET record=%s WHERE id=%s",
                    (Jsonb(job.model_dump(mode="json")), job_id),
                )
                self._event(connection, job_id, status, error or f"Analysis {status}")
        except psycopg.Error:
            raise LedgerError("Job status could not be saved") from None

    def get(self, job_id):
        try:
            with self.ledger._connect() as connection:
                row = connection.execute(
                    "SELECT record FROM verity.api_jobs WHERE id=%s", (job_id,)
                ).fetchone()
                return JobRecord.model_validate(row[0]) if row else None
        except psycopg.Error:
            raise LedgerError("Job could not be read") from None

    def list(self, *, active=False):
        try:
            with self.ledger._connect() as connection:
                rows = connection.execute(
                    "SELECT record FROM verity.api_jobs "
                    "WHERE NOT %s OR record->>'status' IN ('queued','running') "
                    "ORDER BY created_at DESC LIMIT 100",
                    (active,),
                ).fetchall()
                return [JobRecord.model_validate(row[0]) for row in rows]
        except psycopg.Error:
            raise LedgerError("Job list could not be read") from None

    def events(self, job_id, after=0):
        try:
            with self.ledger._connect() as connection:
                rows = connection.execute(
                    "SELECT record FROM verity.api_events WHERE job_id=%s AND sequence>%s "
                    "ORDER BY sequence LIMIT 1000",
                    (job_id, after),
                ).fetchall()
                return [ProgressEvent.model_validate(row[0]) for row in rows]
        except psycopg.Error:
            raise LedgerError("Progress could not be read") from None
