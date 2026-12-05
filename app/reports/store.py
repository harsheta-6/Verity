from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from app.ledger import Ledger, LedgerError
from app.reports.models import ReportRecord, ReportSnapshot, record_digest


class ReportError(LedgerError):
    pass


class ReportStore:
    def __init__(self, ledger: Ledger):
        self.ledger = ledger

    @staticmethod
    def _decode(row) -> ReportRecord | None:
        if row is None:
            return None
        try:
            report = ReportRecord.model_validate(row[2])
            if (
                report.id != row[0]
                or report.snapshot.analysis.run.id != row[1]
                or record_digest(report) != row[3]
            ):
                raise ValueError("Report integrity mismatch")
            return report
        except ValueError:
            raise ReportError("Saved report failed its integrity check") from None

    def get(self, report_id: UUID) -> ReportRecord | None:
        try:
            with self.ledger._connect() as connection:
                return self._decode(
                    connection.execute(
                        "SELECT id,run_id,record,record_sha256 FROM verity.reports WHERE id=%s",
                        (report_id,),
                    ).fetchone()
                )
        except psycopg.Error:
            raise ReportError("Saved report could not be read") from None

    def create(self, run_id: UUID) -> ReportRecord:
        try:
            with self.ledger._connect() as connection:
                existing = connection.execute(
                    "SELECT id,run_id,record,record_sha256 FROM verity.reports WHERE run_id=%s",
                    (run_id,),
                ).fetchone()
                if existing is not None:
                    return self._decode(existing)
                if (
                    connection.execute(
                        "SELECT id FROM verity.runs WHERE id=%s FOR SHARE", (run_id,)
                    ).fetchone()
                    is None
                ):
                    raise ReportError("Run not found")
                analysis = self.ledger.get(run_id)
                review = self.ledger.get_review(run_id)
                if review is None:
                    raise ReportError("Report creation requires a saved claim review")
                report = ReportRecord(snapshot=ReportSnapshot(analysis=analysis, review=review))
                connection.execute(
                    "INSERT INTO verity.reports (id,run_id,record,record_sha256) "
                    "VALUES (%s,%s,%s,%s) ON CONFLICT (run_id) DO NOTHING",
                    (
                        report.id,
                        run_id,
                        Jsonb(report.model_dump(mode="json")),
                        record_digest(report),
                    ),
                )
                return self._decode(
                    connection.execute(
                        "SELECT id,run_id,record,record_sha256 FROM verity.reports WHERE run_id=%s",
                        (run_id,),
                    ).fetchone()
                )
        except psycopg.Error:
            raise ReportError("Report could not be saved") from None
        except ValidationError:
            raise ReportError("Saved ledger evidence is inconsistent") from None
