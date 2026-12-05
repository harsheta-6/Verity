from datetime import UTC
from decimal import Decimal
from typing import Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from app.models import Contract, EvidenceReference, NonBlankText, NonNegativeInt, ResultCell
from app.verify.models import Finding


class SampleSizeRule(Contract):
    count_column: NonNegativeInt
    group_columns: tuple[NonNegativeInt, ...] = ()
    minimum: int = Field(default=30, strict=True, ge=1)

    @model_validator(mode="after")
    def distinct_columns(self) -> Self:
        if len(set(self.group_columns)) != len(self.group_columns):
            raise ValueError("Group columns must be unique")
        if self.count_column in self.group_columns:
            raise ValueError("A count column cannot also label its group")
        return self


class OutlierRule(Contract):
    value_column: NonNegativeInt
    group_columns: tuple[NonNegativeInt, ...] = ()
    reference_value: Decimal | None = None
    relative_change_threshold: Decimal = Field(default=Decimal("0.10"), gt=0)

    @model_validator(mode="after")
    def distinct_columns(self) -> Self:
        if len(set(self.group_columns)) != len(self.group_columns):
            raise ValueError("Group columns must be unique")
        if self.value_column in self.group_columns:
            raise ValueError("An observation column cannot also label its group")
        return self


class PeriodContext(Contract):
    start: AwareDatetime
    end: AwareDatetime
    population_columns: tuple[NonNegativeInt, ...] = Field(min_length=1)
    population_definition: NonBlankText
    metric_unit: NonBlankText

    @model_validator(mode="after")
    def valid_window(self) -> Self:
        if self.end.astimezone(UTC) <= self.start.astimezone(UTC):
            raise ValueError("Periods require an exclusive end after their start")
        if len(set(self.population_columns)) != len(self.population_columns):
            raise ValueError("Population columns must be unique")
        return self


class StatisticalFinding(Finding):
    evidence_refs: list[EvidenceReference] = Field(default_factory=list)


class SampleGroup(Contract):
    group: list[ResultCell]
    row_index: NonNegativeInt
    count: NonNegativeInt
    below_minimum: bool


class OutlierGroup(Contract):
    group: list[ResultCell]
    count: NonNegativeInt
    removed_rows: list[NonNegativeInt] = Field(default_factory=list)
    full_mean: Decimal
    trimmed_mean: Decimal | None = None
    relative_change: Decimal | None = None
    reference_crossed: bool | None = None


class PopulationComparison(Contract):
    left_duration_microseconds: NonNegativeInt
    right_duration_microseconds: NonNegativeInt
    left_members: NonNegativeInt | None = None
    right_members: NonNegativeInt | None = None
    common_members: NonNegativeInt | None = None
    left_only_members: NonNegativeInt | None = None
    right_only_members: NonNegativeInt | None = None


class StatisticalAssessment(Contract):
    tier: Literal[2] = 2
    verification_scope: Literal["statistical_risk_only"] = "statistical_risk_only"
    check: Literal["sample_size", "outlier_sensitivity", "comparability"]
    query_ids: tuple[UUID, ...] = Field(min_length=1, max_length=2)
    decision: Literal["pass", "flagged", "inconclusive"]
    complete: bool
    findings: list[StatisticalFinding] = Field(default_factory=list)
    sample_rule: SampleSizeRule | None = None
    outlier_rule: OutlierRule | None = None
    period_contexts: tuple[PeriodContext, PeriodContext] | None = None
    sample_groups: list[SampleGroup] = Field(default_factory=list)
    outlier_groups: list[OutlierGroup] = Field(default_factory=list)
    population: PopulationComparison | None = None

    @model_validator(mode="after")
    def consistent_decision(self) -> Self:
        flagged = any(finding.severity in ("warning", "error") for finding in self.findings)
        expected = "flagged" if flagged else "pass" if self.complete else "inconclusive"
        if self.decision != expected:
            raise ValueError("Statistical decision must reflect completeness and findings")
        return self
