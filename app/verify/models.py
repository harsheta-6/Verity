"""Contracts for mechanical findings, comparisons, and Tier 1 assessments."""

from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import Field

from app.models import Contract, NonBlankText, NonNegativeInt, QueryRecord


class Finding(Contract):
    code: NonBlankText
    severity: Literal["info", "warning", "error"]
    reason: NonBlankText


class ResultRule(Contract):
    column: NonNegativeInt
    kind: Literal["number", "count", "percent"]
    nonnegative: bool = False
    upper_bound: Decimal | None = None


class ComparisonOptions(Contract):
    numeric_columns: tuple[NonNegativeInt, ...] = ()
    exact_numeric_columns: tuple[NonNegativeInt, ...] = ()
    absolute_tolerance: Decimal = Field(default=Decimal("0.000000001"), ge=0)
    relative_tolerance: Decimal = Field(default=Decimal("0.000001"), ge=0)
    ordered: bool = False


class ComparisonResult(Contract):
    status: Literal["agreed", "disagreed", "inconclusive"]
    reason: NonBlankText


class Tier1Assessment(Contract):
    primary_query_id: UUID
    rederived_query_id: UUID | None = None
    decision: Literal["pass", "flagged", "inconclusive"]
    findings: list[Finding] = Field(default_factory=list)
    comparison: ComparisonResult
    tier: Literal[1] = 1
    verification_scope: Literal["query_checks_only"] = "query_checks_only"


class Tier1Result(Contract):
    assessment: Tier1Assessment
    rederived: QueryRecord | None = None
