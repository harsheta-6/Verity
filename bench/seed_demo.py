"""Save the current scripted Verity demo in the configured state database."""

import argparse
import asyncio
import json

import psycopg

from app.actions.models import ActionRequest
from app.api.jobs import JobManager
from app.api.models import JobRecord, StartRun
from app.api.store import DEMO_SEED_VERSION, SERVER_LOCK, JobStore
from app.api.workflow import draft_action, execute_job
from app.async_tasks import complete_on_cancel
from app.config import Settings, get_settings
from app.ledger import Ledger, LedgerError
from app.retry.ledger import RetryLedger

SEED_LOCK = 766204092


async def _seed_workflow(job, settings, ledger, store):
    diagnostic = await execute_job(job, settings, ledger, store)
    saved = await asyncio.to_thread(RetryLedger(ledger).get, job.id)
    if (
        diagnostic
        or saved is None
        or saved.session.status != "succeeded"
        or len(saved.attempts) != 2
    ):
        raise LedgerError("The scripted demo must finish with two attempts and verified evidence")
    final = saved.attempts[-1].analysis
    pending = await draft_action(
        settings,
        ledger,
        final.run.id,
        ActionRequest(
            kind="ticket", target="finance_review", evidence_claim_ids=[c.id for c in final.claims]
        ),
        "fixture",
    )
    if pending.outbox.state != "awaiting_approval":
        raise LedgerError("The scripted demo must leave its high-risk ticket pending approval")
    await complete_on_cancel(
        asyncio.to_thread(
            store.append, job.id, "action_gated", "High-risk ticket: pending approval", final.run.id
        )
    )


async def ensure_demo(settings: Settings) -> JobRecord:
    """Publish one completed demo per version, sharing state across process restarts."""
    if settings.database_url is None or settings.analytics_database_url is None:
        raise ValueError("Configure state and analytics database URLs before seeding")
    ledger = Ledger(settings.database_url)
    store = JobStore(ledger)
    # This connection holds the global seed lock while the workflow uses ordinary state connections.
    with ledger._connect() as owner:
        owner.commit()
        owner.autocommit = True
        owner.execute("SET statement_timeout = '20s'")
        try:
            await complete_on_cancel(
                asyncio.to_thread(owner.execute, "SELECT pg_advisory_lock(%s)", (SEED_LOCK,))
            )
        except psycopg.errors.QueryCanceled:
            raise LedgerError("Another seed command is still running. Try again shortly.") from None
        await complete_on_cancel(asyncio.to_thread(ledger.initialize))
        existing = await asyncio.to_thread(store.seed_job_id, DEMO_SEED_VERSION)
        if existing is not None:
            saved = await asyncio.to_thread(store.get, existing)
            if saved is None or saved.status != "completed" or saved.error is not None:
                raise LedgerError("Saved demo metadata references an incomplete job")
            return saved
        server_lock = await asyncio.to_thread(
            owner.execute, "SELECT pg_try_advisory_lock(%s)", (SERVER_LOCK,)
        )
        if not server_lock.fetchone()[0]:
            raise LedgerError("Stop Verity before seeding a new demo version")
        manager = JobManager(settings, store, runner=_seed_workflow)
        try:
            job = await manager.start(StartRun(max_retries=1))
            await manager.tasks[job.id]
            saved = await asyncio.to_thread(store.get, job.id)
            if saved is None or saved.status != "completed" or saved.error is not None:
                raise LedgerError("Demo seed did not complete. Inspect the saved job history.")
            owner.execute(
                "INSERT INTO verity.demo_seeds (version, job_id) VALUES (%s,%s)",
                (DEMO_SEED_VERSION, saved.id),
            )
            return saved
        finally:
            await manager.close()


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    try:
        job = asyncio.run(ensure_demo(get_settings()))
    except (ValueError, LedgerError, psycopg.Error) as exc:
        message = str(exc) if isinstance(exc, LedgerError) else "Check the database configuration."
        print(f"Demo seed failed. {message}")
        return 1
    print(json.dumps({"demo_job_id": str(job.id), "demo_seed_version": DEMO_SEED_VERSION}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
