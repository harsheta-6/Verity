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
    """Install a JSON handler with run IDs and configured-secret redaction."""
    handler = logging.StreamHandler(stream if stream is not None else sys.stderr)
    handler.setFormatter(JsonFormatter(secrets))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # Suppress library logs that may expose credentials, headers or SQL.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    logging.getLogger("sqlglot").setLevel(logging.ERROR)
