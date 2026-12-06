import asyncio
from contextlib import AsyncExitStack
from types import SimpleNamespace

from app.actions.cli import propose
from app.actions.store import ActionStore
from app.agents.analyst import Analyst
from app.agents.extractor import ClaimExtractor
from app.agents.judge import LLMJudge
from app.agents.rederive import Rederiver
from app.async_tasks import complete_on_cancel
from app.claims.service import ClaimReviewer
from app.config import Settings
from app.models import NarrativeDraft, SqlDraft
from app.providers import ChatCompletionProvider, ProviderError, RateLimitError
from app.reports.store import ReportStore
from app.retry.evidence import RecordingExecutor
from app.retry.ledger import RetryLedger
from app.retry.service import RetryWorkflow
from app.sandbox.executor import SandboxedExecutor
from app.schema import SchemaInspector
from app.verify.router import StatisticsRunner, TierRouter
from app.verify.tier1 import Tier1Verifier


async def draft_action(settings, ledger, run_id, request, mode):
    args = SimpleNamespace(
        kind=request.kind,
        target=request.target,
        claim_ids=request.evidence_claim_ids,
        cadence=request.cadence,
        supersedes=request.supersedes_action_id,
        fixture=mode == "fixture",
        run_id=run_id,
    )
    return await propose(args, settings, ActionStore(ledger))


async def execute_job(job, settings, ledger, events):
    from app.actions.models import ActionRequest

    current_run = None
    blocked = None
    diagnostics = {}

    async def publish(stage, message, run_id=None):
        await complete_on_cancel(
            asyncio.to_thread(events.append, job.id, stage, message, run_id or current_run)
        )

    class ObservedProvider:
        def __init__(self, provider, role):
            self.provider, self.role = provider, role
            self.model_name = provider.model_name

        async def structured(self, *args, **kwargs):
            try:
                result = await self.provider.structured(*args, **kwargs)
            except ProviderError as exc:
                message = f"{self.role.capitalize()}: {exc.message}"
                if isinstance(exc, RateLimitError) and exc.retry_after_seconds is not None:
                    if 1 <= exc.retry_after_seconds <= 86_400:
                        message += f" Suggested wait: {exc.retry_after_seconds:.0f} seconds."
                diagnostics[current_run] = message
                await publish("provider_failed", message)
                raise
            if self.role == "analyst":
                if isinstance(result, SqlDraft):
                    await publish("sql_written", "Analyst SQL written; sandbox validation follows")
                elif isinstance(result, NarrativeDraft):
                    await publish(
                        "draft_ready", "Unverified draft saved next; claims are not yet facts"
                    )
            return result

    class ObservedExecutor(SandboxedExecutor):
        def execute(self, sql, dataset, run_id, *, role="primary"):
            result = super().execute(sql, dataset, run_id, role=role)
            if result.error and result.error.startswith("query_timeout:"):
                message = (
                    f"{role.capitalize()} SQL timed out. Try a narrower date range or aggregation."
                )
                diagnostics[run_id] = message
                events.append(job.id, "query_timeout", message, run_id)
            elif result.truncated:
                message = (
                    f"{role.capitalize()} SQL reached the row cap. Narrow or aggregate the result."
                )
                diagnostics[run_id] = message
                events.append(job.id, "query_truncated", message, run_id)
            elif role == "primary" and result.result_rows == [[None]]:
                limitation = {
                    "clarification_required": "The question needs a more specific metric or scope.",
                    "data_unavailable": "The selected dataset lacks data for this question.",
                }.get(result.result_columns[0])
                if limitation:
                    diagnostics[run_id] = limitation
                    events.append(job.id, "query_limitation", limitation, run_id)
            events.append(
                job.id,
                "query_executed",
                f"{role.capitalize()} query finished: "
                + ("failed" if result.error else f"{result.row_count} observed rows"),
                run_id,
            )
            return result

    class ObservedExtractor(ClaimExtractor):
        async def extract(self, *args):
            claims = await super().extract(*args)
            await publish(
                "claims_extracted", f"Extracted {len(claims)} claims; checking their evidence"
            )
            return claims

    class ObservedAnalyst:
        provider_mode = job.request.mode

        async def analyze(self, *args, **kwargs):
            nonlocal current_run
            current_run = kwargs["run"].id
            await publish("attempt_started", "Started a new analysis attempt")
            return await analyst.analyze(*args, **kwargs)

    class ObservedReviewer:
        mode = job.request.mode

        def __init__(self, reviewer):
            self.reviewer, self.router = reviewer, reviewer.router

        async def review(self, run_id):
            nonlocal blocked
            await publish(
                "verification_started", "Running independent re-derivation and tier routing"
            )
            result = await self.reviewer.review(run_id)
            counts = {
                status: sum(v.status == status for v in result.verdicts)
                for status in ("supported", "contradicted", "unverifiable")
            }
            await publish(
                "verdicts_ready", ", ".join(f"{n} {status}" for status, n in counts.items())
            )
            await complete_on_cancel(asyncio.to_thread(ReportStore(ledger).create, run_id))
            await publish("report_ready", "Saved evidence-linked report for this attempt")
            if job.request.draft_alert and any(v.status != "supported" for v in result.verdicts):
                ids = [claim.id for claim in result.claims if claim.type != "causal"]
                if ids:
                    request = ActionRequest(
                        kind="alert", target="regional_lead", evidence_claim_ids=ids
                    )
                    record = await draft_action(settings, ledger, run_id, request, job.request.mode)
                    blocked = record if record.action.gate_result == "blocked" else blocked
                    await publish("action_blocked", "Alert blocked by unresolved evidence")
            return result

    async with AsyncExitStack() as stack:
        if job.request.mode == "fixture":
            from bench.retry_cases import RetryFixtures
            from bench.verification_cases import judge_provider

            fixtures = RetryFixtures(settings, "retry_browser_demo")
            providers = {
                role: await stack.enter_async_context(fixtures.provider(role))
                for role in ("analyst", "extractor", "rederiver")
            }
            judge = await stack.enter_async_context(judge_provider(settings))
            question = fixtures.case.question
        else:
            providers = {
                role: await stack.enter_async_context(
                    ChatCompletionProvider(settings, purpose=role)
                )
                for role in ("analyst", "extractor", "rederiver")
            }
            judge_settings = Settings(
                **(settings.model_dump() | {"model_name": settings.judge_model_name})
            )
            judge = await stack.enter_async_context(
                ChatCompletionProvider(judge_settings, purpose="judge")
            )
            question = job.request.question
        inspector = SchemaInspector(
            settings.analytics_database_url, cache=job.request.mode == "live"
        )
        executor = ObservedExecutor(settings.analytics_database_url)
        verification_executor = RecordingExecutor(executor, ledger)
        analyst = Analyst(
            ObservedProvider(providers["analyst"], "analyst"),
            inspector,
            executor,
            ledger,
            provider_mode=job.request.mode,
        )
        router = TierRouter(
            LLMJudge(
                ObservedProvider(judge, "judge"), analyst_model=providers["analyst"].model_name
            ),
            StatisticsRunner(verification_executor),
        )
        reviewer = ClaimReviewer(
            ObservedExtractor(providers["extractor"]),
            Tier1Verifier(
                Rederiver(
                    ObservedProvider(providers["rederiver"], "rederiver"), verification_executor
                )
            ),
            inspector,
            ledger,
            mode=job.request.mode,
            router=router,
        )
        result = await RetryWorkflow(
            ObservedAnalyst(), ObservedReviewer(reviewer), RetryLedger(ledger)
        ).run(
            question,
            job.request.dataset,
            max_retries=job.request.max_retries,
            session_id=job.id,
        )
        if job.request.draft_alert and result.session.status == "succeeded":
            final = result.attempts[-1].analysis
            request = ActionRequest(
                kind="alert",
                target="regional_lead",
                evidence_claim_ids=[claim.id for claim in final.claims],
                supersedes_action_id=blocked.action.id if blocked else None,
            )
            record = await draft_action(settings, ledger, final.run.id, request, job.request.mode)
            await publish("action_gated", f"Corrected alert: {record.outbox.state}", final.run.id)
        await publish("workflow_finished", f"Verification session: {result.session.status}")
        if result.session.status == "exhausted":
            attempt = result.attempts[-1].analysis
            return (
                diagnostics.get(attempt.run.id)
                or attempt.error
                or attempt.claim_review_error
                or "Some claims could not be verified. Inspect the final attempt's evidence."
            )
        return None
