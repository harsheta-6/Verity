import asyncio
import logging

logger = logging.getLogger(__name__)


async def complete_on_cancel(awaitable):
    task = asyncio.ensure_future(awaitable)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        try:
            if not task.cancelled():
                task.result()
        except Exception as exc:
            logger.error("cancelled_work.failed", extra={"error_type": type(exc).__name__})
        raise
