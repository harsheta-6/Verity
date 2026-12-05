"""Shared data contracts for Verity's analysis and verification pipeline.

These models validate record structure. Database foreign keys, SQL safety, and
verification/action policies are enforced by their respective services.
"""

from datetime import UTC, datetime
from enum import IntEnum, StrEnum
from typing import Annotated, Literal, Self
from uuid import UUID, uuid4

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    StrictBool,
    StrictFloat,
    StrictInt,
    StringConstraints,
    field_validator,
    model_validator,
)

NonBlankText = Annotated[str, StringConstraints(min_length=1, pattern=r"\S")]
NonNegativeInt = Annotated[int, Field(strict=True, ge=0)]
# Preserve bool/int/float distinctions. Normalize dates and exact decimals to
# strings at the executor boundary rather than silently converting precision.
ResultCell = str | StrictInt | StrictFloat | StrictBool | None
MAX_RESULT_ROWS = 1_000


class Contract(BaseModel):
    """Reject unknown fields and non-finite numeric values at record boundaries."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, validate_default=True)


class RunStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class QueryRole(StrEnum):
    PRIMARY = "primary"
    REDERIVED = "rederived"


class ClaimType(StrEnum):
    NUMERIC = "numeric"
    COMPARISON = "comparison"
    TREND = "trend"
    CAUSAL = "causal"
    OTHER = "other"


class VerificationTier(IntEnum):
    MECHANICAL = 1
    STATISTICAL = 2
    LLM_JUDGE = 3


class VerdictStatus(StrEnum):
    SUPPORTED = "supported"
    CONTRADICTED = "contradicted"
    UNVERIFIABLE = "unverifiable"


class ActionKind(StrEnum):
    INTERNAL_NOTE = "internal_note"
    ALERT = "alert"
    TICKET = "ticket"
    SCHEDULED_QUERY = "scheduled_query"


class RiskTier(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class GateResult(StrEnum):
    PENDING = "pending"
    ALLOWED = "allowed"
    BLOCKED = "blocked"


class ApprovalState(StrEnum):
    NOT_REQUIRED = "not_required"
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class MutationType(StrEnum):
    NONE = "none"
    DROP_FILTER = "drop_filter"
    JOIN_TYPE = "join_type"
    FAN_OUT = "fan_out"
    DATE_BOUNDARY = "date_boundary"
    REMOVE_DISTINCT = "remove_distinct"
    DENOMINATOR = "denominator"


class BenchmarkExpected(StrEnum):
    CORRECT = "correct"
    FAULTY = "faulty"


class Run(Contract):
    id: UUID = Field(default_factory=uuid4)
    question: NonBlankText
    dataset: NonBlankText
    status: RunStatus = RunStatus.PENDING
    created_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))


class QueryRecord(Contract):
    """A query attempt, including its capped result or execution error.

    row_count is the number of rows observed by the executor, not necessarily
    the database's full result size. On truncation it is a lower bound.
    """

    id: UUID = Field(default_factory=uuid4)
    run_id: UUID
    role: QueryRole
    sql: NonBlankText
    executed_sql: NonBlankText | None = None
    result_columns: list[NonBlankText] = Field(default_factory=list)
    result_rows: list[list[ResultCell]] = Field(default_factory=list, max_length=MAX_RESULT_ROWS)
    row_count: NonNegativeInt
    runtime_ms: Annotated[float, Field(strict=True, ge=0)]
    error: NonBlankText | None = None
    truncated: bool = False

    @field_validator("result_rows", mode="before")
    @classmethod
    def require_normalized_cells(cls, value: object) -> object:
        if not isinstance(value, (list, tuple)):
            raise ValueError("Result rows must be an array")
        for row in value:
            if not isinstance(row, (list, tuple)):
                raise ValueError("Each result row must be an array")
            if any(type(cell) not in (str, int, float, bool, type(None)) for cell in row):
                raise ValueError("Result cells must be normalized to JSON scalars")
        return value

    @model_validator(mode="after")
    def consistent_result(self) -> Self:
        if self.error is not None:
            if self.result_columns or self.result_rows or self.row_count or self.truncated:
                raise ValueError("Failed queries cannot contain result data")
            return self
        if not self.result_columns:
            raise ValueError("Successful queries must describe their result columns")
        if any(len(row) != len(self.result_columns) for row in self.result_rows):
            raise ValueError("Every result row must match the number of columns")
        if self.truncated:
            if self.row_count <= len(self.result_rows):
                raise ValueError("Truncation requires observing more rows than are stored")
        elif self.row_count != len(self.result_rows):
            raise ValueError("Complete results must store every observed row")
        return self


class CellReference(Contract):
    """Zero-based positions in the linked query's stored result, not database row IDs."""

    row_index: NonNegativeInt
    column_index: NonNegativeInt


class TextSpan(Contract):
    start: NonNegativeInt
    end: NonNegativeInt

    @model_validator(mode="after")
    def nonempty(self) -> Self:
        if self.end <= self.start:
            raise ValueError("Text spans must be nonempty")
        return self


class NumericAssertion(Contract):
    span: TextSpan
    operation: Literal["cell", "difference", "percent_change", "ratio_percent"] = "cell"
    cells: list[CellReference] = Field(min_length=1, max_length=2)
    unit: Literal["number", "count", "percent", "percentage_points", "usd", "usd_cents", "eur"]

    @model_validator(mode="after")
    def operand_count(self) -> Self:
        if len(self.cells) != (1 if self.operation == "cell" else 2):
            raise ValueError("Numeric operation has the wrong number of operands")
        return self


class LabelAssertion(Contract):
    span: TextSpan
    cell: CellReference


class ClaimDraft(Contract):
    text: NonBlankText
    type: ClaimType
    source_span: TextSpan
    assertions: list[NumericAssertion] = Field(default_factory=list, max_length=30)
    labels: list[LabelAssertion] = Field(default_factory=list, max_length=20)


class ExtractedClaims(Contract):
    claims: list[ClaimDraft] = Field(min_length=1, max_length=100)


class Claim(Contract):
    id: UUID = Field(default_factory=uuid4)
    run_id: UUID
    text: NonBlankText
    type: ClaimType
    referenced_cells: list[CellReference] = Field(default_factory=list)
    linked_query: UUID | None = None
    source_span: TextSpan | None = None
    assertions: list[NumericAssertion] = Field(default_factory=list)
    labels: list[LabelAssertion] = Field(default_factory=list)

    @model_validator(mode="after")
    def cells_have_query(self) -> Self:
        if self.referenced_cells and self.linked_query is None:
            raise ValueError("Cell references require a linked query")
        return self


class EvidenceReference(Contract):
    """Point to a whole query result, or one of its stored cells."""

    query_id: UUID
    cell: CellReference | None = None


class Verdict(Contract):
    claim_id: UUID
    tier: VerificationTier
    status: VerdictStatus
    confidence: Annotated[float, Field(strict=True, ge=0, le=1)]
    reason: NonBlankText
    evidence_refs: list[EvidenceReference] = Field(default_factory=list)

    @model_validator(mode="after")
    def supported_has_evidence(self) -> Self:
        if self.status == VerdictStatus.SUPPORTED and not self.evidence_refs:
            raise ValueError("Supported verdicts require an evidence reference")
        return self


class Action(Contract):
    """A proposed action; gate eligibility and human approval are separate states."""

    id: UUID = Field(default_factory=uuid4)
    run_id: UUID
    kind: ActionKind
    payload: dict[str, JsonValue]
    risk_tier: RiskTier
    evidence_claim_ids: list[UUID] = Field(min_length=1)
    gate_result: GateResult = GateResult.PENDING
    gate_reasons: list[NonBlankText] = Field(default_factory=list)
    approval_state: ApprovalState = ApprovalState.NOT_REQUIRED

    @model_validator(mode="after")
    def consistent_gate_metadata(self) -> Self:
        if self.gate_result == GateResult.BLOCKED and not self.gate_reasons:
            raise ValueError("Blocked actions require a reason")
        if self.risk_tier == RiskTier.HIGH and self.approval_state == ApprovalState.NOT_REQUIRED:
            raise ValueError("High-risk actions require an explicit approval state")
        return self


class BenchmarkCase(Contract):
    """A reference query and optional faulty candidate, before or after evaluation."""

    id: UUID = Field(default_factory=uuid4)
    base_query: NonBlankText
    candidate_query: NonBlankText | None = None
    mutation_type: MutationType = MutationType.NONE
    expected: BenchmarkExpected
    verifier_outcome: VerdictStatus | None = None

    @model_validator(mode="after")
    def consistent_mutation(self) -> Self:
        if self.expected == BenchmarkExpected.CORRECT:
            if self.mutation_type != MutationType.NONE or self.candidate_query is not None:
                raise ValueError("Correct baseline cases must use the unmodified base query")
        elif (
            self.mutation_type == MutationType.NONE
            or self.candidate_query is None
            or self.candidate_query.strip() == self.base_query.strip()
        ):
            raise ValueError("Faulty cases require a mutation type and a changed candidate query")
        return self


class SqlDraft(Contract):
    sql: Annotated[NonBlankText, Field(max_length=20_000)]


class NarrativeDraft(Contract):
    text: Annotated[NonBlankText, Field(max_length=12_000)]
    caveats: list[NonBlankText] = Field(default_factory=list, max_length=20)


class AnalysisResult(Contract):
    run: Run
    queries: list[QueryRecord] = Field(default_factory=list)
    narrative: NarrativeDraft | None = None
    error: NonBlankText | None = None
    provider_mode: Literal["live", "fixture"]
    verification_status: Literal["not_run", "mechanical_claims_checked", "claim_checks_failed"] = (
        "not_run"
    )
    claims: list[Claim] = Field(default_factory=list)
    verdicts: list[Verdict] = Field(default_factory=list)
    claim_review_error: str | None = None
