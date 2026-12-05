"""Mechanical query assessment; this does not create claim-level verdicts."""

from app.agents.rederive import Rederiver
from app.datasets import Dataset
from app.models import QueryRecord
from app.providers import ProviderError
from app.schema import SchemaDescription
from app.verify.compare import compare_results
from app.verify.intent import check_question_contract
from app.verify.lint import lint_sql
from app.verify.models import (
    ComparisonOptions,
    ComparisonResult,
    Finding,
    ResultRule,
    Tier1Assessment,
    Tier1Result,
)
from app.verify.sanity import check_result


def assess_query(
    primary: QueryRecord,
    schema: SchemaDescription,
    rederived: QueryRecord | None,
    *,
    rules: tuple[ResultRule, ...] = (),
    comparison: ComparisonOptions | None = None,
    question: str | None = None,
) -> Tier1Assessment:
    findings = lint_sql(primary.sql, schema) + check_result(primary, rules)
    if question is not None:
        findings += check_question_contract(question, primary.sql, schema)
    compared = (
        compare_results(primary, rederived, comparison)
        if rederived is not None
        else ComparisonResult(status="inconclusive", reason="No independent result is available")
    )
    if compared.status == "disagreed":
        findings.append(
            Finding(code="rederivation_mismatch", severity="error", reason=compared.reason)
        )
    elif compared.status == "inconclusive":
        findings.append(
            Finding(code="comparison_inconclusive", severity="info", reason=compared.reason)
        )
    decision = "pass"
    if any(finding.severity in ("warning", "error") for finding in findings):
        decision = "flagged"
    elif compared.status == "inconclusive":
        decision = "inconclusive"
    return Tier1Assessment(
        primary_query_id=primary.id,
        rederived_query_id=None if rederived is None else rederived.id,
        decision=decision,
        findings=findings,
        comparison=compared,
    )


class Tier1Verifier:
    def __init__(self, rederiver: Rederiver) -> None:
        self.rederiver = rederiver

    async def verify(
        self,
        question: str,
        dataset: Dataset,
        schema: SchemaDescription,
        primary: QueryRecord,
        *,
        rules: tuple[ResultRule, ...] = (),
        comparison: ComparisonOptions | None = None,
    ) -> Tier1Result:
        try:
            rederived = await self.rederiver.derive(question, dataset, schema, primary.run_id)
        except ProviderError:
            rederived = None
        assessment = assess_query(
            primary, schema, rederived, rules=rules, comparison=comparison, question=question
        )
        return Tier1Result(assessment=assessment, rederived=rederived)
