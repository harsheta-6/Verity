from datetime import UTC, datetime
from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from app.claims.contracts import ClaimReview
from app.models import (
    Action,
    ActionKind,
    AnalysisResult,
    Contract,
    EvidenceReference,
    NonBlankText,
    NonNegativeInt,
)
from app.retry.models import RetrySession

Target = Literal[
    "local_notes",
    "regional_lead",
    "ticket_queue",
    "query_schedule",
    "external_review",
    "finance_review",
]
Template = Literal["record", "request_review", "investigate", "follow_up"]
OutboxState = Literal["blocked", "awaiting_approval", "ready", "simulated", "rejected"]


class ActionRequest(Contract):
    kind: ActionKind
    target: Target
    evidence_claim_ids: list[UUID] = Field(min_length=1, max_length=100)
    cadence: Literal["once", "daily", "weekly"] | None = None
    supersedes_action_id: UUID | None = None

    @model_validator(mode="after")
    def consistent_request(self) -> Self:
        if len(set(self.evidence_claim_ids)) != len(self.evidence_claim_ids):
            raise ValueError("Action evidence claim IDs must be unique")
        if self.kind == "scheduled_query":
            self.cadence = self.cadence or "daily"
        elif self.cadence is not None:
            raise ValueError("Only scheduled queries can have a cadence")
        return self


class ActionDraft(Contract):
    template: Template
    evidence_claim_ids: list[UUID] = Field(min_length=1, max_length=100)
    followup_sql: str | None = Field(default=None, min_length=1, max_length=20000)


class DraftAttempt(Contract):
    state: Literal["drafted", "skipped", "failed"]
    model_name: str | None = None
    draft: ActionDraft | None = None
    error: str | None = None

    @model_validator(mode="after")
    def coherent_draft(self) -> Self:
        if (self.state == "drafted") != (self.draft is not None):
            raise ValueError("A completed draft requires its structured response")
        if self.state == "failed" and not self.error:
            raise ValueError("Failed drafting requires a sanitized error")
        return self


class ActionFact(Contract):
    claim_id: UUID
    text: NonBlankText


class ActionPayload(Contract):
    title: NonBlankText
    body: NonBlankText
    target: Target
    audience: Literal["internal", "external"]
    financial_impact: bool
    template: Template
    facts: list[ActionFact] = Field(default_factory=list)
    followup_sql: str | None = None
    cadence: Literal["once", "daily", "weekly"] | None = None
    simulation_only: Literal[True] = True


class EvidenceSnapshot(Contract):
    analysis: AnalysisResult
    review: ClaimReview | None = None
    retry_session: RetrySession | None = None

    @model_validator(mode="after")
    def same_source(self) -> Self:
        if self.review is not None and (
            self.review.run_id != self.analysis.run.id
            or self.review.claims != self.analysis.claims
            or self.review.verdicts != self.analysis.verdicts
        ):
            raise ValueError("Action evidence must come from one saved run and review")
        return self


class AdversarialDraft(Contract):
    outcome: Literal["clear", "concerns", "unverifiable"]
    confidence: float = Field(strict=True, ge=0, le=1)
    reason: NonBlankText = Field(max_length=2000)
    issues: list[NonBlankText] = Field(default_factory=list, max_length=20)
    checked_claim_ids: list[UUID] = Field(min_length=1, max_length=100)
    evidence_refs: list[EvidenceReference] = Field(default_factory=list, max_length=100)


class AdversarialAssessment(Contract):
    outcome: Literal["clear", "concerns", "unverifiable"]
    reason: NonBlankText
    issues: list[NonBlankText] = Field(default_factory=list)
    checked_claim_ids: list[UUID] = Field(default_factory=list)
    evidence_refs: list[EvidenceReference] = Field(default_factory=list)
    model_name: NonBlankText
    confidence: float = Field(default=0.0, strict=True, ge=0, le=1)
    minimum_confidence: float = Field(default=0.8, strict=True, ge=0, le=1)
    evidence_sha256: NonBlankText
    payload_sha256: NonBlankText
    created_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))


class OutboxRecord(Contract):
    action_id: UUID
    state: OutboxState
    version: NonNegativeInt = 0
    updated_at: AwareDatetime


class ActionEvent(Contract):
    sequence: NonNegativeInt
    event: NonBlankText
    actor: NonBlankText
    reason: NonBlankText
    from_state: OutboxState | None
    to_state: OutboxState
    payload_sha256: NonBlankText
    created_at: AwareDatetime


class ActionRecord(Contract):
    action: Action
    request: ActionRequest
    draft_attempt: DraftAttempt
    adversarial: AdversarialAssessment | None = None
    outbox: OutboxRecord
    events: list[ActionEvent] = Field(min_length=1)
    evidence_sha256: NonBlankText
    payload_sha256: NonBlankText
    provider_mode: Literal["fixture", "live"]
    created_at: AwareDatetime

    @model_validator(mode="after")
    def coherent_outbox(self) -> Self:
        if self.action.id != self.outbox.action_id:
            raise ValueError("Outbox entry must reference its action")
        if (
            self.action.kind != self.request.kind
            or self.action.evidence_claim_ids != self.request.evidence_claim_ids
        ):
            raise ValueError("The action must retain its requested kind and evidence")
        payload = ActionPayload.model_validate(self.action.payload)
        if payload.target != self.request.target or payload.cadence != self.request.cadence:
            raise ValueError("Action destinations and cadence must match the request")
        if self.action.gate_result == "allowed" and self.draft_attempt.state != "drafted":
            raise ValueError("Allowed actions require a completed structured draft")
        if (
            self.outbox.state in ("ready", "simulated", "awaiting_approval", "rejected")
            and self.action.gate_result != "allowed"
        ):
            raise ValueError("Only gate-allowed actions may advance in the outbox")
        if self.outbox.state in ("ready", "simulated") and self.action.approval_state not in (
            "not_required",
            "approved",
        ):
            raise ValueError("Pending or rejected approval cannot be released")
        if self.outbox.state == "awaiting_approval" and (
            self.action.risk_tier != "high" or self.action.approval_state != "pending"
        ):
            raise ValueError("Only pending high-risk actions await approval")
        if self.outbox.state == "rejected" and self.action.approval_state != "rejected":
            raise ValueError("Rejected outbox entries need a recorded rejection")
        if self.outbox.state == "blocked" and self.action.gate_result != "blocked":
            raise ValueError("Blocked outbox entries need a blocked gate")
        if [event.sequence for event in self.events] != list(range(len(self.events))):
            raise ValueError("Action events must be contiguous and ordered")
        if self.events[0].from_state is not None or self.events[0].event != "proposed":
            raise ValueError("Action history must start with its proposal")
        if any(event.payload_sha256 != self.payload_sha256 for event in self.events):
            raise ValueError("Action event history must bind the immutable payload")
        if any(
            current.from_state != previous.to_state
            for previous, current in zip(self.events, self.events[1:], strict=False)
        ):
            raise ValueError("Action event transitions must form one continuous history")
        if (
            self.action.risk_tier == "high"
            and self.action.approval_state == "approved"
            and not any(
                event.event == "approve"
                and event.from_state == "awaiting_approval"
                and event.to_state == "ready"
                and event.actor.strip().casefold() not in ("system", "agent", "model")
                for event in self.events
            )
        ):
            raise ValueError("High-risk approval needs its explicit operator event")
        if (
            self.events[-1].to_state != self.outbox.state
            or self.events[-1].sequence != self.outbox.version
        ):
            raise ValueError("Outbox state and version must match its event history")
        return self
