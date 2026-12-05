from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import Field, model_validator

from app.models import Contract, NonBlankText, QueryRecord, SqlDraft, Verdict
from app.verify.statistical_models import (
    OutlierRule,
    PeriodContext,
    SampleSizeRule,
    StatisticalAssessment,
)


class SampleCheck(SqlDraft):
    kind: Literal["sample_size"] = "sample_size"
    rule: SampleSizeRule


class OutlierCheck(SqlDraft):
    kind: Literal["outlier_sensitivity"] = "outlier_sensitivity"
    rule: OutlierRule


class ComparabilityCheck(Contract):
    kind: Literal["comparability"] = "comparability"
    left_sql: Annotated[NonBlankText, Field(max_length=20_000)]
    right_sql: Annotated[NonBlankText, Field(max_length=20_000)]
    left_period: PeriodContext
    right_period: PeriodContext


StatisticalCheck = Annotated[
    SampleCheck | OutlierCheck | ComparabilityCheck, Field(discriminator="kind")
]


class ClaimRoute(Contract):
    claim_id: UUID
    mechanical: Verdict
    statistics: list[StatisticalAssessment] = Field(default_factory=list)
    statistical_state: Literal["not_needed", "missing_plan", "checked", "blocked"]
    judge: Verdict | None = None
    judge_model: str | None = None
    analyst_model: str | None = None
    reason: NonBlankText
    final: Verdict

    @model_validator(mode="after")
    def coherent_trace(self) -> Self:
        if bool(self.statistics) != (self.statistical_state == "checked"):
            raise ValueError("A checked statistical stage requires its assessments")
        if self.mechanical.claim_id != self.claim_id or self.mechanical.tier != 1:
            raise ValueError("Routing requires a matching Tier 1 verdict")
        if self.final.claim_id != self.claim_id:
            raise ValueError("Final verdict belongs to a different claim")
        if self.judge is not None:
            if (
                self.judge.claim_id != self.claim_id
                or self.judge.tier != 3
                or self.final != self.judge
            ):
                raise ValueError("Judge trace must match the final Tier 3 verdict")
            if (
                not self.judge_model
                or not self.analyst_model
                or (self.judge_model.strip().casefold() == self.analyst_model.strip().casefold())
            ):
                raise ValueError("Judge traces require distinct model identities")
        elif self.final.tier == 3:
            raise ValueError("A Tier 3 final verdict needs a judge trace")
        if self.final.status == "supported" and self.final.tier in (1, 2):
            if self.mechanical.status != "supported":
                raise ValueError("Statistics cannot promote unverified numeric evidence")
        if self.mechanical.status == "contradicted" and self.final != self.mechanical:
            raise ValueError("Later tiers cannot override a mechanical contradiction")
        if (
            self.final.status == "supported"
            and self.statistics
            and any(not item.complete or item.decision != "pass" for item in self.statistics)
        ):
            raise ValueError("Statistical warnings and gaps cannot be overridden")
        if self.final.status == "supported" and self.statistical_state in (
            "missing_plan",
            "blocked",
        ):
            raise ValueError("Missing statistical context cannot support a claim")
        if self.final.status == "supported" and self.final.tier == 2 and not self.statistics:
            raise ValueError("Tier 2 support requires passing statistical evidence")
        return self


class RoutingResult(Contract):
    route: ClaimRoute
    queries: list[QueryRecord] = Field(default_factory=list)
