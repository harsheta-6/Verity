"""JSON logging with run IDs carried safely across concurrent async tasks."""

import json
import logging
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import TextIO
from uuid import UUID, uuid4

_run_id: ContextVar[str] = ContextVar("verity_run_id", default="-")
_EVENT_FIELDS = ("operation", "attempt", "max_attempts", "error_type", "retry_in_seconds")


def get_run_id() -> str:
    return _run_id.get()


@contextmanager
def run_context(run_id: UUID | str | None = None) -> Iterator[str]:
    """Bind a run ID, restoring the previous context even if the run fails."""
    value = str(uuid4() if run_id is None else UUID(str(run_id)))
    token = _run_id.set(value)
    try:
        yield value
    finally:
        _run_id.reset(token)


class JsonFormatter(logging.Formatter):
    def __init__(self, secrets: Iterable[str] = ()) -> None:
        super().__init__()
        self._secrets = tuple(sorted({value for value in secrets if value}, key=len, reverse=True))

    def format(self, record: logging.LogRecord) -> str:
        entry = {
            "timestamp": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "run_id": get_run_id(),
            "message": record.getMessage(),
        }
        for field in _EVENT_FIELDS:
            if hasattr(record, field):
                entry[field] = getattr(record, field)
        if record.exc_info and record.exc_info[0]:
            # Exception messages and tracebacks may contain prompts or credentials.
            entry["error_type"] = record.exc_info[0].__name__
        for field, value in entry.items():
            if isinstance(value, str):
                for secret in self._secrets:
                    value = value.replace(secret, "[REDACTED]")
                entry[field] = value
        return json.dumps(entry, ensure_ascii=False, allow_nan=False)


def configure_logging(
    level: str = "INFO", *, stream: TextIO | None = None, secrets: Iterable[str] = ()
) -> None:
    """Configure once at an entry point; repeated calls replace the JSON handler.

    All records routed through the root logger get a run_id, with '-' for startup
    events outside a run. Known configured secrets are redacted as a second line
    of defense; callers must still avoid logging sensitive messages.
    """
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(JsonFormatter(secrets))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # HTTP debug output can include request URLs and headers.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    # SQLGlot's unsupported-syntax warnings can echo the submitted SQL.
    logging.getLogger("sqlglot").setLevel(logging.ERROR)
