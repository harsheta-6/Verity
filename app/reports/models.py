import json
from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal, Self
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from app.agents.extractor import audit_coverage
from app.claims.contracts import ClaimReview
from app.models import AnalysisResult, Contract


class ReportSnapshot(Contract):
    analysis: AnalysisResult
    review: ClaimReview

    @model_validator(mode="after")
    def reviewed_evidence(self) -> Self:
        analysis, review = self.analysis, self.review
        if analysis.run.status != "completed" or analysis.narrative is None:
            raise ValueError("Reports require a completed analysis")
        expected_status = (
            "claim_checks_failed"
            if review.status == "failed"
            else "routed_claims_checked"
            if review.routes
            else "mechanical_claims_checked"
        )
        if (
            analysis.verification_status != expected_status
            or review.run_id != analysis.run.id
            or review.extraction_mode != analysis.provider_mode
            or review.claims != analysis.claims
            or review.verdicts != analysis.verdicts
            or review.error != analysis.claim_review_error
            or review.narrative_sha256 != sha256(analysis.narrative.text.encode()).hexdigest()
        ):
            raise ValueError("Report analysis and review must be the same saved snapshot")
        audit_coverage(analysis.narrative.text, analysis.claims)
        queries = {query.id: query for query in analysis.queries}
        if len(queries) != len(analysis.queries) or any(
            query.run_id != analysis.run.id for query in analysis.queries
        ):
            raise ValueError("Report queries require unique identities in the same run")
        primary = queries.get(review.primary_query_id)
        if primary is None or primary.role != "primary":
            raise ValueError("Report requires its saved primary query")
        for query in [
            *review.statistical_queries,
            *([review.rederived] if review.rederived else []),
        ]:
            if queries.get(query.id) != query:
                raise ValueError("Verifier queries must match the saved evidence")
        for claim in analysis.claims:
            query = queries.get(claim.linked_query)
            if query is None:
                raise ValueError("Claim query is missing")
            for cell in claim.referenced_cells:
                self._check_cell(query, cell)
        records = [*review.verdicts]
        for route in review.routes:
            records.append(route.mechanical)
            if route.judge is not None:
                records.append(route.judge)
            records.extend(finding for item in route.statistics for finding in item.findings)
        for record in records:
            for ref in record.evidence_refs:
                query = queries.get(ref.query_id)
                if query is None:
                    raise ValueError("Report citation references a missing or foreign query")
                if ref.cell is not None:
                    self._check_cell(query, ref.cell)
                if getattr(record, "status", None) == "supported" and (
                    query.error or query.truncated
                ):
                    raise ValueError("Failed or truncated evidence cannot support a report claim")
        return self

    @staticmethod
    def _check_cell(query, cell):
        if cell.row_index >= len(query.result_rows) or cell.column_index >= len(
            query.result_columns
        ):
            raise ValueError("Report citation references a missing result cell")


class ReportRecord(Contract):
    id: UUID = Field(default_factory=uuid4)
    created_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))
    renderer_version: Literal[1] = 1
    snapshot: ReportSnapshot

    @property
    def path(self) -> str:
        return f"/reports/{self.id}"

    def evidence_path(self, claim_id: UUID) -> str:
        if claim_id not in {claim.id for claim in self.snapshot.analysis.claims}:
            raise ValueError("Claim does not belong to this report")
        return f"{self.path}/claims/{claim_id}"


def record_digest(record: ReportRecord) -> str:
    serialized = json.dumps(record.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return sha256(serialized.encode()).hexdigest()
