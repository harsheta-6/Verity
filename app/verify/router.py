import asyncio
import re

import sqlglot
from sqlglot import exp

from app.agents.judge import LLMJudge
from app.async_tasks import complete_on_cancel
from app.claims.text import CAUSAL, mentions
from app.models import EvidenceReference, Verdict, VerificationTier
from app.verify.numeric import match_claim
from app.verify.routing_models import ClaimRoute, ComparabilityCheck, OutlierCheck, RoutingResult
from app.verify.statistical import (
    check_comparability,
    check_outlier_sensitivity,
    check_sample_sizes,
)


class StatisticsRunner:
    def __init__(self, executor):
        self.executor = executor

    async def _execute(self, sql, dataset, run_id):
        return await complete_on_cancel(
            asyncio.to_thread(self.executor.execute, sql, dataset, run_id, role="statistical")
        )

    async def run(self, plans, dataset, run_id):
        queries, assessments = [], []
        for plan in plans:
            if isinstance(plan, ComparabilityCheck):
                left = await self._execute(plan.left_sql, dataset, run_id)
                right = await self._execute(plan.right_sql, dataset, run_id)
                queries.extend([left, right])
                assessments.append(
                    check_comparability(left, right, plan.left_period, plan.right_period)
                )
            else:
                query = await self._execute(plan.sql, dataset, run_id)
                queries.append(query)
                check = (
                    check_outlier_sensitivity
                    if isinstance(plan, OutlierCheck)
                    else check_sample_sizes
                )
                assessments.append(check(query, plan.rule))
        return assessments, queries


class TierRouter:
    def __init__(self, judge: LLMJudge | None, statistics_runner=None, statistics_planner=None):
        self.judge = judge
        self.statistics_runner = statistics_runner
        self.statistics_planner = statistics_planner

    async def verify(self, claim, primary, dataset, assessment):
        mechanical = match_claim(claim, primary, dataset.id, assessment)
        statistics, queries = [], []

        def finish(final, reason, *, state="not_needed", judged=None):
            return RoutingResult(
                route=ClaimRoute(
                    claim_id=claim.id,
                    mechanical=mechanical,
                    statistics=statistics,
                    statistical_state=state,
                    judge=judged,
                    judge_model=self.judge.model_name if judged is not None else None,
                    analyst_model=self.judge.analyst_model if judged is not None else None,
                    reason=reason,
                    final=final,
                ),
                queries=queries,
            )

        def abstain(tier, reason):
            return Verdict(
                claim_id=claim.id,
                tier=tier,
                status="unverifiable",
                confidence=0.0,
                reason=reason,
                evidence_refs=[EvidenceReference(query_id=primary.id)],
            )

        if claim.type == "causal" or CAUSAL.search(claim.text):
            return finish(mechanical, "causal_policy")
        if mechanical.status == "contradicted":
            return finish(mechanical, "mechanical_contradiction")
        if (
            assessment is None
            or assessment.primary_query_id != primary.id
            or assessment.decision != "pass"
            or primary.error
            or primary.truncated
            or not primary.result_rows
            or claim.run_id != primary.run_id
            or claim.linked_query != primary.id
        ):
            return finish(
                abstain(1, "Query evidence did not pass Tier 1"), "query_evidence_blocked"
            )
        if (claim.type != "other" or mentions(claim.text)) and mechanical.status != "supported":
            return finish(mechanical, "numeric_binding_unresolved")
        if re.search(
            r"\bstatistically significant\b|\bp[ -]?value\b|\bconfidence interval\b",
            claim.text,
            re.I,
        ):
            return finish(
                abstain(2, "No formal significance test supports this statement"),
                "significance_not_established",
                state="blocked",
            )
        plans = self.statistics_planner(claim, primary) if self.statistics_planner else ()
        try:
            mean_in_evidence = (
                bool(claim.assertions)
                and sqlglot.parse_one(primary.sql, read="postgres").find(exp.Avg) is not None
            )
        except (sqlglot.errors.SqlglotError, ValueError, RecursionError):
            mean_in_evidence = True
        needs_statistics = (
            bool(plans)
            or mean_in_evidence
            or claim.type in ("comparison", "trend")
            or bool(re.search(r"\bmean\b|\baverage\b", claim.text, re.I))
        )
        state = "not_needed"
        final = mechanical
        if needs_statistics:
            if not plans or self.statistics_runner is None:
                return finish(
                    abstain(
                        2,
                        "Statistical context is required but no trusted evidence plan "
                        "is configured",
                    ),
                    "statistical_context_missing",
                    state="missing_plan",
                )
            statistics, queries = await self.statistics_runner.run(plans, dataset, primary.run_id)
            state = "checked"
            if any(item.decision != "pass" or not item.complete for item in statistics):
                final = abstain(
                    2, "Statistical evidence raised a warning or could not be completed"
                )
                final.evidence_refs += [EvidenceReference(query_id=query.id) for query in queries]
                return finish(final, "statistical_review_required", state=state)
            if mechanical.status == "supported":
                final = mechanical.model_copy(
                    deep=True,
                    update={
                        "tier": VerificationTier.STATISTICAL,
                        "reason": "Numeric evidence matches and configured statistical checks pass",
                    },
                )
                final.evidence_refs += [EvidenceReference(query_id=query.id) for query in queries]
        if claim.type in ("other", "comparison", "trend"):
            if self.judge is None:
                return finish(
                    abstain(2, "Independent semantic judge is unavailable"),
                    "judge_unavailable",
                    state=state,
                )
            judged = await self.judge.judge(claim, primary)
            if judged.status == "supported":
                judged.evidence_refs += list(final.evidence_refs)
            return finish(judged, "independent_judge", state=state, judged=judged)
        return finish(final, "numeric_checks_settled", state=state)
