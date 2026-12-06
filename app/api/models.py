from datetime import UTC, datetime
from typing import Literal, Self
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, model_validator

from app.models import Contract, NonBlankText


class StartRun(Contract):
    mode: Literal["fixture", "live"] = "fixture"
    dataset: Literal["synthetic_ecommerce", "uci_bank_marketing"] = "synthetic_ecommerce"
    question: NonBlankText | None = Field(default=None, max_length=4000)
    max_retries: int = Field(default=2, strict=True, ge=0, le=2)
    draft_alert: bool = True

    @model_validator(mode="after")
    def explicit_mode(self) -> Self:
        if self.mode == "fixture":
            if self.question is not None or self.dataset != "synthetic_ecommerce":
                raise ValueError("The scripted demo uses its fixed question and synthetic dataset")
        elif self.question is None:
            raise ValueError("Live analysis requires a question")
        return self


class JobRecord(Contract):
    id: UUID = Field(default_factory=uuid4)
    request: StartRun
    status: Literal["queued", "running", "completed", "failed", "cancelled"] = "queued"
    created_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))
    error: str | None = None


class ProgressEvent(Contract):
    sequence: int = Field(strict=True, gt=0)
    stage: NonBlankText
    message: NonBlankText
    run_id: UUID | None = None
    created_at: AwareDatetime = Field(default_factory=lambda: datetime.now(UTC))


class ActionDecision(Contract):
    expected_version: int = Field(strict=True, ge=0)
    actor: NonBlankText = Field(max_length=100)
    reason: NonBlankText = Field(max_length=2000)
