"""An atomic mechanical-review snapshot ready for the private ledger."""

from typing import Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from app.models import Claim, Contract, QueryRecord, Verdict
from app.verify.models import Tier1Assessment
from app.verify.numeric import CAUSAL


class ClaimReview(Contract):
    run_id: UUID
    primary_query_id: UUID
    narrative_sha256: str
    extraction_mode: Literal["fixture", "live"]
    status: Literal["complete", "failed"] = "complete"
    claims: list[Claim] = Field(min_length=1)
    verdicts: list[Verdict] = Field(min_length=1)
    assessment: Tier1Assessment | None = None
    rederived: QueryRecord | None = None
    error: str | None = None

    @model_validator(mode="after")
    def complete_ledger(self) -> Self:
        ids = [claim.id for claim in self.claims]
        if len(set(ids)) != len(ids) or {v.claim_id for v in self.verdicts} != set(ids):
            raise ValueError("Every claim requires a verdict and unique identity")
        if len(self.verdicts) != len(self.claims):
            raise ValueError("Mechanical reviews require exactly one verdict per claim")
        if any(
            claim.run_id != self.run_id or claim.linked_query != self.primary_query_id
            for claim in self.claims
        ):
            raise ValueError("Claims must belong to the reviewed run and primary query")
        if self.rederived is not None and (
            self.rederived.run_id != self.run_id or self.rederived.role != "rederived"
        ):
            raise ValueError("Re-derived evidence must belong to the same run")
        if (
            self.assessment is not None
            and self.assessment.primary_query_id != self.primary_query_id
        ):
            raise ValueError("Tier 1 assessment references a different primary query")
        if self.assessment is not None and self.assessment.rederived_query_id != (
            None if self.rederived is None else self.rederived.id
        ):
            raise ValueError("Re-derived query and assessment must agree")
        for claim, verdict in zip(self.claims, self.verdicts, strict=True):
            cited = {(cell.row_index, cell.column_index) for cell in claim.referenced_cells}
            bindings = {
                (cell.row_index, cell.column_index)
                for assertion in claim.assertions
                for cell in assertion.cells
            } | {(label.cell.row_index, label.cell.column_index) for label in claim.labels}
            if cited != bindings:
                raise ValueError("Claim cell references must match their text bindings")
            if verdict.claim_id != claim.id or verdict.tier != 1:
                raise ValueError("Mechanical verdicts must align with their claims and tier")
            if verdict.status == "supported" and (
                claim.type not in ("numeric", "comparison", "trend")
                or not claim.assertions
                or not cited
                or CAUSAL.search(claim.text)
                or self.assessment is None
                or self.assessment.decision != "pass"
            ):
                raise ValueError("Supported numeric evidence requires passing query checks")
            if verdict.status == "supported" and not cited.issubset(
                {
                    (ref.cell.row_index, ref.cell.column_index)
                    for ref in verdict.evidence_refs
                    if ref.query_id == self.primary_query_id and ref.cell is not None
                }
            ):
                raise ValueError("Supported verdicts must retain every primary cell citation")
        if (self.status == "failed") != (self.error is not None):
            raise ValueError("Failed reviews require an error")
        return self
