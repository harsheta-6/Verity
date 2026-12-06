import asyncio
import logging

from app.async_tasks import complete_on_cancel
from app.datasets import get_dataset
from app.ledger import LedgerError
from app.logging import run_context
from app.models import Run
from app.retry.feedback import build_feedback
from app.retry.models import RetrySession, fully_supported

logger = logging.getLogger(__name__)


class RetryWorkflowError(LedgerError):
    pass


class RetryWorkflow:
    def __init__(self, analyst, reviewer, history):
        if analyst.provider_mode != reviewer.mode or reviewer.router is None:
            raise ValueError(
                "Retry verification requires routed review in the analyst's provider mode"
            )
        self.analyst, self.reviewer, self.history = analyst, reviewer, history

    async def run(self, question, dataset_id, *, max_retries=2, session_id=None):
        dataset = get_dataset(dataset_id)
        session = RetrySession(
            **({"id": session_id} if session_id is not None else {}),
            question=question,
            dataset=dataset.id,
            provider_mode=self.analyst.provider_mode,
            max_retries=max_retries,
        )
        feedback = None

        async def durable(method, *args, **kwargs):
            return await complete_on_cancel(asyncio.to_thread(method, *args, **kwargs))

        with run_context(session.id):
            try:
                await durable(self.history.create, session)
                for index in range(session.max_retries + 1):
                    run = Run(question=question, dataset=dataset.id)
                    await durable(self.history.add_attempt, session.id, index, run, feedback)
                    logger.info("retry.attempt_started")
                    analysis = await self.analyst.analyze(
                        question, dataset.id, run=run, feedback=feedback
                    )
                    if analysis.run.status == "completed":
                        analysis = await self.reviewer.review(run.id)
                    review = await asyncio.to_thread(self.history.state.get_review, run.id)
                    if fully_supported(analysis, review):
                        await durable(self.history.finish, session.id, "succeeded")
                        break
                    feedback = build_feedback(analysis, review)
                else:
                    await durable(
                        self.history.finish, session.id, "exhausted", error="retry_budget_exhausted"
                    )
            except asyncio.CancelledError:

                def settle_cancelled():
                    self.history.abort_active(session.id, "retry_cancelled")
                    saved = self.history.get(session.id)
                    if saved is not None and saved.session.status == "running":
                        self.history.finish(session.id, "cancelled", error="retry_cancelled")

                await complete_on_cancel(asyncio.to_thread(settle_cancelled))
                logger.warning("retry.cancelled")
                raise
            except Exception as exc:
                logger.error("retry.failed", extra={"error_type": type(exc).__name__})
                try:
                    await durable(self.history.abort_active, session.id, "retry_workflow_failed")
                    saved = await asyncio.to_thread(self.history.get, session.id)
                    if saved is not None and saved.session.status == "running":
                        await durable(
                            self.history.finish,
                            session.id,
                            "failed",
                            error=f"{type(exc).__name__}: retry_workflow_failed",
                        )
                except Exception as storage_error:
                    logger.error(
                        "retry.cleanup_failed", extra={"error_type": type(storage_error).__name__}
                    )
                raise RetryWorkflowError(
                    "Retry workflow failed; inspect its saved session history"
                ) from None
            logger.info("retry.finished")
            return await asyncio.to_thread(self.history.get, session.id)
