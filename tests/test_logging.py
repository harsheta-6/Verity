"""Run attribution, concurrent isolation, and safe JSON log output."""

import asyncio
import io
import json
import logging
from uuid import uuid4

import httpx

from app.config import Settings
from app.logging import configure_logging, get_run_id, run_context
from app.providers import ChatCompletionProvider, ProviderAuthenticationError


def test_logs_have_json_fields_and_a_startup_run_id():
    stream = io.StringIO()
    configure_logging(stream=stream)
    logging.getLogger("verity.test").info("startup")
    record = json.loads(stream.getvalue())
    assert record["run_id"] == "-"
    assert record["level"] == "INFO"
    assert record["logger"] == "verity.test"
    assert record["message"] == "startup"
    assert record["timestamp"].endswith("+00:00")


def test_nested_context_restores_parent_even_on_failure():
    parent, child = uuid4(), uuid4()
    assert get_run_id() == "-"
    with run_context(parent):
        try:
            with run_context(child):
                assert get_run_id() == str(child)
                raise RuntimeError("stop")
        except RuntimeError:
            pass
        assert get_run_id() == str(parent)
    assert get_run_id() == "-"


def test_concurrent_tasks_keep_their_own_run_ids_on_every_log_line():
    stream = io.StringIO()
    configure_logging(stream=stream)
    ids = [uuid4(), uuid4()]

    async def worker(run_id):
        with run_context(run_id):
            logging.getLogger("verity.test").info(str(run_id))
            await asyncio.sleep(0)
            logging.getLogger("third_party.test").warning(str(run_id))

    async def run():
        await asyncio.gather(*(worker(run_id) for run_id in ids))

    asyncio.run(run())
    records = [json.loads(line) for line in stream.getvalue().splitlines()]
    assert len(records) == 4
    assert {record["run_id"] for record in records} == {str(value) for value in ids}
    assert all(record["run_id"] == record["message"] for record in records)
    assert get_run_id() == "-"


def test_known_secrets_are_redacted_and_exceptions_do_not_dump_messages():
    stream = io.StringIO()
    configure_logging(stream=stream, secrets=["known-key"])
    logger = logging.getLogger("verity.test")
    logger.warning("accidental known-key\nnew line")
    try:
        raise ValueError("unregistered-private-exception-data")
    except ValueError:
        logger.exception("operation.failed")
    output = stream.getvalue()
    assert "known-key" not in output
    assert "unregistered-private-exception-data" not in output
    records = [json.loads(line) for line in output.splitlines()]
    assert len(records) == 2
    assert "[REDACTED]" in records[0]["message"]
    assert records[1]["error_type"] == "ValueError"


def test_reconfiguration_does_not_duplicate_records_and_respects_level():
    stream = io.StringIO()
    configure_logging(stream=stream)
    configure_logging("WARNING", stream=stream)
    logger = logging.getLogger("verity.test")
    logger.info("hidden")
    logger.warning("visible")
    assert len(stream.getvalue().splitlines()) == 1


def test_provider_failure_logs_use_run_id_without_credentials_or_payloads():
    stream = io.StringIO()
    configure_logging(stream=stream)
    run_id = uuid4()

    async def run():
        config = Settings(_env_file=None, model_api_key="private-api-key")
        transport = httpx.MockTransport(
            lambda request: httpx.Response(401, text="private-response")
        )
        with run_context(run_id):
            async with ChatCompletionProvider(config, transport=transport) as provider:
                try:
                    await provider.complete("private-prompt")
                except ProviderAuthenticationError:
                    pass

    asyncio.run(run())
    output = stream.getvalue()
    for value in ["private-api-key", "private-response", "private-prompt"]:
        assert value not in output
    records = [json.loads(line) for line in output.splitlines()]
    assert [record["message"] for record in records] == [
        "provider.request.started",
        "provider.request.failed",
    ]
    assert all(record["run_id"] == str(run_id) for record in records)
    assert records[-1]["error_type"] == "ProviderAuthenticationError"
