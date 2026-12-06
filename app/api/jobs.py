import asyncio
import logging

from app.api.models import JobRecord
from app.api.workflow import execute_job
from app.async_tasks import complete_on_cancel
from app.ledger import LedgerError
from app.retry.ledger import RetryLedger

logger = logging.getLogger(__name__)


class CapacityError(LedgerError):
    pass


class JobManager:
    def __init__(self, settings, store, *, limit=2, runner=execute_job):
        self.settings, self.store, self.limit, self.runner = settings, store, limit, runner
        self.tasks = {}
        self.lock = asyncio.Lock()

    async def start(self, request):
        async with self.lock:
            if len(self.tasks) >= self.limit:
                raise CapacityError("Two analyses are already active; try again after one finishes")
            job = JobRecord(request=request)
            try:
                await complete_on_cancel(asyncio.to_thread(self.store.create, job))
            except asyncio.CancelledError:
                await complete_on_cancel(
                    asyncio.to_thread(
                        self.store.transition,
                        job.id,
                        "cancelled",
                        error="Request cancelled before launch",
                    )
                )
                raise
            task = asyncio.create_task(self._execute(job))
            self.tasks[job.id] = task

            def settled(task):
                self.tasks.pop(job.id, None)
                if not task.cancelled() and task.exception() is not None:
                    logger.error("api.job_storage_failed")

            task.add_done_callback(settled)
            return job

    async def _execute(self, job):
        deadline = asyncio.timeout(self.settings.workflow_timeout_seconds)
        try:
            await complete_on_cancel(asyncio.to_thread(self.store.transition, job.id, "running"))
            async with deadline:
                diagnostic = await self.runner(job, self.settings, self.store.ledger, self.store)
        except asyncio.CancelledError:
            await complete_on_cancel(
                asyncio.to_thread(
                    self.store.transition,
                    job.id,
                    "cancelled",
                    error="Server stopped; analysis cancelled",
                )
            )
            raise
        except TimeoutError:
            if not deadline.expired():
                logger.error("api.job_failed")
            status = "failed"
            diagnostic = (
                "Analysis reached its time limit. Try a narrower question or fewer retries."
                if deadline.expired()
                else "Analysis failed; inspect the saved attempt history"
            )
        except Exception:
            logger.error("api.job_failed")
            status, diagnostic = "failed", "Analysis failed; inspect the saved attempt history"
        else:
            status = "completed"
        await complete_on_cancel(
            asyncio.to_thread(self.store.transition, job.id, status, error=diagnostic)
        )

    def recover(self):
        history = RetryLedger(self.store.ledger)
        for job in self.store.list(active=True):
            saved = history.get(job.id)
            if saved is not None and saved.session.status == "running":
                history.abort_active(job.id, "server_restarted")
                history.finish(job.id, "cancelled", error="server_restarted")
            self.store.transition(job.id, "failed", error="Server restarted before job completion")

    async def close(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
