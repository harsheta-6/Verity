from datetime import UTC, datetime
from typing import Literal, Self
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from app.claims.contracts import ClaimReview
from app.models import AnalysisResult, Contract, NonBlankText, NonNegativeInt


class FeedbackFinding(Contract):
    code: NonBlankText
    reason: NonBlankText


class ClaimFeedback(Contract):
    claim_id: UUID
    text: NonBlankText
    status: Literal["contradicted", "unverifiable"]
    reason: NonBlankText


class VerifierFeedback(Contract):
    source_run_id: UUID
    verification_status: NonBlankText
    previous_sql: str | None = None
    analysis_error: str | None = None
    extraction_error: str | None = None
    findings: list[FeedbackFinding] = Field(default_factory=list, max_length=20)
    claims: list[ClaimFeedback] = Field(default_factory=list, max_length=20)
    omitted_findings: NonNegativeInt = 0
    omitted_claims: NonNegativeInt = 0
    truncated: bool = False


class RetrySession(Contract):
    id: UUID = Field(default_factory=uuid4)
    question: NonBlankText = Field(max_length=4000)
    dataset: NonBlankText
    provider_mode: Literal["fixture", "live"]
    max_retries: int = Field(default=2, strict=True, ge=0, le=2)
    status: Literal["running", "succeeded", "exhausted", "failed", "cancelled"] = "running"
    created_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))
    final_run_id: UUID | None = None
    error: NonBlankText | None = None


class RetryAttempt(Contract):
    index: int = Field(strict=True, ge=0, le=2)
    analysis: AnalysisResult
    review: ClaimReview | None = None
    input_feedback: VerifierFeedback | None = None

    @model_validator(mode="after")
    def matching_review(self) -> Self:
        if self.review is not None and (
            self.review.run_id != self.analysis.run.id
            or self.review.claims != self.analysis.claims
            or self.review.verdicts != self.analysis.verdicts
        ):
            raise ValueError("Attempt review must match its saved analysis")
        return self


def fully_supported(analysis: AnalysisResult, review: ClaimReview | None) -> bool:
    return bool(
        analysis.run.status == "completed"
        and analysis.verification_status == "routed_claims_checked"
        and analysis.claims
        and analysis.verdicts
        and len(analysis.claims) == len(analysis.verdicts)
        and all(verdict.status == "supported" for verdict in analysis.verdicts)
        and review is not None
        and review.run_id == analysis.run.id
        and review.claims == analysis.claims
        and review.verdicts == analysis.verdicts
        and review.extraction_mode == analysis.provider_mode
        and review.status == "complete"
        and review.assessment is not None
        and review.assessment.decision == "pass"
    )


class RetryResult(Contract):
    session: RetrySession
    attempts: list[RetryAttempt] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def coherent_history(self) -> Self:
        if [attempt.index for attempt in self.attempts] != list(range(len(self.attempts))):
            raise ValueError("Retry attempts must be contiguous and ordered")
        if len(self.attempts) > self.session.max_retries + 1:
            raise ValueError("Retry history exceeds its configured budget")
        run_ids = [attempt.analysis.run.id for attempt in self.attempts]
        if len(run_ids) != len(set(run_ids)):
            raise ValueError("Every retry needs its own immutable run")
        for index, attempt in enumerate(self.attempts):
            analysis = attempt.analysis
            if (
                analysis.run.question != self.session.question
                or analysis.run.dataset != self.session.dataset
                or analysis.provider_mode != self.session.provider_mode
            ):
                raise ValueError("Retry attempts must retain question, dataset and provider mode")
            if index == 0 and attempt.input_feedback is not None:
                raise ValueError("The initial attempt cannot have retry feedback")
            if index and (
                attempt.input_feedback is None
                or attempt.input_feedback.source_run_id != run_ids[index - 1]
            ):
                raise ValueError("Feedback must come from the immediately preceding attempt")
        if self.session.status != "running":
            if self.session.final_run_id != (run_ids[-1] if run_ids else None):
                raise ValueError("Terminal sessions must reference their latest attempt")
            if any(
                attempt.analysis.run.status in ("pending", "running") for attempt in self.attempts
            ):
                raise ValueError("Terminal retry histories cannot contain active analyses")
        if self.session.status == "succeeded" and (
            not self.attempts
            or not fully_supported(self.attempts[-1].analysis, self.attempts[-1].review)
        ):
            raise ValueError("Successful sessions require a fully supported final attempt")
        if (
            self.session.status == "exhausted"
            and len(self.attempts) != self.session.max_retries + 1
        ):
            raise ValueError("Exhaustion requires using the configured attempt budget")
        if (
            self.session.status == "exhausted"
            and self.attempts
            and fully_supported(self.attempts[-1].analysis, self.attempts[-1].review)
        ):
            raise ValueError("A fully supported final attempt cannot be exhausted")
        return self
