"""Provider behavior through HTTP transport, without network calls or real keys."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest
from pydantic import StrictInt, ValidationError

from app.config import Settings
from app.models import Contract
from app.providers import (
    ChatCompletionProvider,
    MalformedOutputError,
    ProviderAuthenticationError,
    ProviderConfigurationError,
    ProviderRefusalError,
    ProviderRequestError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RateLimitError,
    _retry_after,
)


class SampleOutput(Contract):
    total: StrictInt


def settings(**changes):
    return Settings(
        _env_file=None,
        **(
            {"model_api_key": "test-secret", "model_base_url": "https://model.invalid/v1"} | changes
        ),
    )


def response(content="Ready.", **changes):
    choice = {"message": {"content": content}, "finish_reason": "stop"} | changes
    return httpx.Response(200, json={"choices": [choice]})


def execute(replies, *, structured=False, config=None):
    requests = []
    sleeps = []
    queue = iter(replies)

    def handle(request):
        requests.append(request)
        reply = next(queue)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    async def sleep(delay):
        sleeps.append(delay)

    async def run():
        async with ChatCompletionProvider(
            config or settings(),
            transport=httpx.MockTransport(handle),
            sleep=sleep,
            random_value=lambda: 0.0,
        ) as provider:
            if structured:
                return await provider.structured("Compute total.", SampleOutput)
            return await provider.complete("Say ready.", system_prompt="Be concise.")

    return lambda: asyncio.run(run()), requests, sleeps


def test_plain_completion_sends_auth_model_and_separate_messages():
    call, requests, sleeps = execute([response()])
    assert call() == "Ready."
    request = requests[0]
    assert str(request.url) == "https://model.invalid/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer test-secret"
    body = json.loads(request.content)
    assert body["model"] == "gpt-4.1-mini"
    assert body["messages"] == [
        {"role": "system", "content": "Be concise."},
        {"role": "user", "content": "Say ready."},
    ]
    assert "response_format" not in body
    assert sleeps == []


def test_structured_completion_returns_a_validated_model_and_sends_schema():
    call, requests, _ = execute([response('{"total": 7}')], structured=True)
    result = call()
    assert isinstance(result, SampleOutput)
    assert result.total == 7
    schema = json.loads(requests[0].content)["response_format"]
    assert schema["type"] == "json_schema"
    assert schema["json_schema"]["schema"] == SampleOutput.model_json_schema()
    assert schema["json_schema"]["strict"] is False


@pytest.mark.parametrize("invalid", ["not json", '{"total": "seven"}', '{"total": 7, "extra": 1}'])
def test_invalid_structured_output_is_retried_then_validated(invalid):
    call, requests, sleeps = execute([response(invalid), response('{"total": 7}')], structured=True)
    assert call().total == 7
    assert len(requests) == 2
    assert sleeps == [0.5]


def test_persistent_malformed_output_has_a_clear_error_and_bounded_attempts():
    call, requests, sleeps = execute([response("bad")] * 3, structured=True)
    with pytest.raises(MalformedOutputError) as caught:
        call()
    assert caught.value.attempts == 3
    assert len(requests) == 3
    assert sleeps == [0.5, 1.0]
    assert "bad" not in str(caught.value)


def test_rate_limit_honors_retry_after_before_retrying():
    call, requests, sleeps = execute(
        [httpx.Response(429, headers={"Retry-After": "2"}), response()]
    )
    assert call() == "Ready."
    assert len(requests) == 2
    assert sleeps == [2.0]


def test_long_rate_limit_returns_immediately_without_retrying_early():
    call, requests, sleeps = execute([httpx.Response(429, headers={"Retry-After": "120"})])
    with pytest.raises(RateLimitError) as caught:
        call()
    assert caught.value.retry_after_seconds == 120
    assert caught.value.attempts == 1
    assert len(requests) == 1
    assert sleeps == []


def test_persistent_rate_limit_preserves_error_type_and_attempt_count():
    call, requests, sleeps = execute([httpx.Response(429)] * 3)
    with pytest.raises(RateLimitError) as caught:
        call()
    assert caught.value.attempts == 3
    assert len(requests) == 3
    assert sleeps == [0.5, 1.0]


@pytest.mark.parametrize("status", [408, 409, 500, 502, 503])
def test_transient_http_errors_retry(status):
    call, requests, sleeps = execute([httpx.Response(status), response()])
    assert call() == "Ready."
    assert len(requests) == 2
    assert sleeps == [0.5]


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, ProviderAuthenticationError),
        (403, ProviderAuthenticationError),
        (400, ProviderRequestError),
        (404, ProviderRequestError),
        (302, ProviderRequestError),
    ],
)
def test_nonretryable_errors_never_replay_or_expose_response_body(status, error):
    call, requests, sleeps = execute([httpx.Response(status, text="private-response-data")])
    with pytest.raises(error) as caught:
        call()
    assert caught.value.attempts == 1
    assert "private-response-data" not in str(caught.value)
    assert len(requests) == 1
    assert sleeps == []


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (httpx.ReadTimeout("private-details"), ProviderTimeoutError),
        (httpx.ConnectError("private-details"), ProviderUnavailableError),
    ],
)
def test_transport_errors_are_sanitized_and_bounded(failure, error):
    call, requests, sleeps = execute([failure] * 3)
    with pytest.raises(error) as caught:
        call()
    assert caught.value.attempts == 3
    assert "private-details" not in str(caught.value)
    assert len(requests) == 3
    assert len(sleeps) == 2


@pytest.mark.parametrize(
    "reply",
    [
        response("", message={"refusal": "Private refusal reason"}),
        response("", finish_reason="content_filter"),
    ],
)
def test_refusal_is_not_retried(reply):
    call, requests, sleeps = execute([reply])
    with pytest.raises(ProviderRefusalError):
        call()
    assert len(requests) == 1
    assert sleeps == []


@pytest.mark.parametrize(
    "reply",
    [
        httpx.Response(200, text="not JSON"),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json=[]),
        response("", finish_reason="length"),
        response(" "),
        response([{"text": "unsupported content parts"}]),
        httpx.Response(200, json={"choices": [{"message": None}]}),
    ],
)
def test_bad_envelopes_and_truncated_content_never_return_as_success(reply):
    call, _, _ = execute([reply], config=settings(model_max_attempts=1))
    with pytest.raises(MalformedOutputError):
        call()


def test_timeout_also_bounds_the_whole_attempt_and_closes_client():
    async def handler(request):
        await asyncio.sleep(1)
        return response()

    async def run():
        provider = ChatCompletionProvider(
            settings(model_timeout_seconds=0.01, model_max_attempts=1),
            transport=httpx.MockTransport(handler),
        )
        async with provider:
            with pytest.raises(ProviderTimeoutError):
                await provider.complete("Ready?")
        assert provider._client.is_closed

    asyncio.run(run())


def test_cancellation_propagates_without_retrying():
    call, requests, sleeps = execute([asyncio.CancelledError()])
    with pytest.raises(asyncio.CancelledError):
        call()
    assert len(requests) == 1
    assert sleeps == []


@pytest.mark.parametrize("header", ["garbage", "nan", "inf"])
def test_invalid_retry_after_is_ignored(header):
    assert _retry_after(httpx.Response(429, headers={"Retry-After": header})) is None


def test_retry_after_http_date_and_past_dates():
    future = format_datetime(datetime.now(UTC) + timedelta(seconds=60), usegmt=True)
    delay = _retry_after(httpx.Response(429, headers={"Retry-After": future}))
    assert 58 <= delay <= 60
    assert _retry_after(httpx.Response(429, headers={"Retry-After": "-1"})) == 0


def test_missing_key_fails_before_creating_a_client():
    with pytest.raises(ProviderConfigurationError):
        ChatCompletionProvider(settings(model_api_key=None))


def test_invalid_prompts_and_output_types_fail_without_a_request():
    requests = []

    def handler(request):
        requests.append(request)
        return response()

    async def run():
        async with ChatCompletionProvider(settings(), transport=httpx.MockTransport(handler)) as p:
            with pytest.raises(ValueError):
                await p.complete(" ")
            with pytest.raises(ValueError):
                await p.complete("Ready?", system_prompt=" ")
            with pytest.raises(TypeError):
                await p.structured("Ready?", dict)

    asyncio.run(run())
    assert requests == []


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/v1",
        "https://user:secret@example.com/v1",
        "https://example.com/v1?key=secret",
        "https://example.com/v1#fragment",
    ],
)
def test_provider_endpoint_rejects_insecure_or_embedded_credentials(url):
    with pytest.raises(ValidationError):
        settings(model_base_url=url)


def test_local_provider_endpoint_allows_http():
    assert settings(model_base_url="http://localhost:8000/v1").model_base_url.scheme == "http"


@pytest.mark.parametrize(
    "changes",
    [
        {"model_max_attempts": 0},
        {"model_max_attempts": 6},
        {"model_timeout_seconds": 0},
        {"model_timeout_seconds": float("nan")},
        {"model_name": " "},
    ],
)
def test_provider_configuration_bounds(changes):
    with pytest.raises(ValidationError):
        settings(**changes)
