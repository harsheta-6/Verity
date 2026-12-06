# Provider and logging foundations

## Interface

`app/providers.py` exposes an async `ModelProvider` protocol with two methods:

```python
async def complete(prompt: str, *, system_prompt: str | None = None) -> str: ...


async def structured(
    prompt: str, output_model: type[T], *, system_prompt: str | None = None
) -> T: ...
```

`T` is a Pydantic model. `structured()` sends its JSON Schema to the provider and
validates the returned JSON with `output_model.model_validate_json()`. This runs
the model's type checks and custom validators before returning an object.
Malformed JSON, schema mismatches, blank content, and truncated completions are
failures. Markdown fences are not stripped to rescue invalid output.

`ChatCompletionProvider` is the first adapter. It uses the OpenAI-compatible
`POST {VERITY_MODEL_BASE_URL}/chat/completions` API, bearer authentication, and
non-streaming text messages. The endpoint/model are configuration values; separate
instances can use different settings for the analyst, re-deriver, and judge later.
Other provider APIs can implement the same protocol without changing agent code.

The configured model must support `response_format.type="json_schema"`.
Provider-side `strict` is false because our contracts contain defaults and
constraints outside some providers' strict schema subsets. Local Pydantic
validation is always required. Unsupported endpoints/models fail with a typed
request error; there is no silent downgrade to unvalidated text.

## Example use

```python
import asyncio

from pydantic import BaseModel, ConfigDict, StrictBool

from app.config import get_settings
from app.logging import configure_logging, run_context
from app.providers import ChatCompletionProvider, ModelProvider


class Readiness(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ready: StrictBool


async def probe(provider: ModelProvider) -> Readiness:
    return await provider.structured("Return ready=true.", Readiness)


async def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    with run_context():
        async with ChatCompletionProvider(settings) as provider:
            result = await probe(provider)
            print(result.model_dump_json())


if __name__ == "__main__":
    asyncio.run(main())
```

This example requires an API key and makes a real request. The async context
manager closes the owned HTTP client, including when a call fails. Missing keys
fail before creating a client. Non-HTTPS base URLs are accepted only on loopback
hosts for local providers. Embedded credentials, query strings, and fragments in
the base URL are rejected; credentials belong in `VERITY_MODEL_API_KEY`.

## Retry and error contract

Every public provider error derives from `ProviderError`. Error messages are safe
summaries; they omit response bodies, prompts, generated content, and credentials.
`attempts` records the number of requests attempted (zero for a missing key).

| Error | Behavior |
| --- | --- |
| `RateLimitError` | HTTP 429; retry within the attempt and delay bounds |
| `MalformedOutputError` | Bad response envelope, incomplete content, invalid JSON, or failed Pydantic validation; retry |
| `ProviderTimeoutError` | HTTP timeout or whole-attempt timeout; retry |
| `ProviderUnavailableError` | Transport failure, HTTP 408/409, or server error; retry |
| `ProviderAuthenticationError` | HTTP 401/403; fail immediately |
| `ProviderRequestError` | Other non-success HTTP status, including redirects; fail immediately |
| `ProviderRefusalError` | Explicit refusal or content filtering; fail immediately |
| `ProviderConfigurationError` | Missing API key; fail before the first request |

Retries use exponential backoff with jitter: 0.5–1 seconds after attempt one,
1–2 after attempt two, doubling up to an eight-second cap. The total number of
attempts is configurable from one to five and defaults to three. A final failed
attempt raises its specific error type without an extra sleep.

`Retry-After` supports seconds and HTTP dates. A valid delay is honored when it
fits the eight-second bound. Longer delays return the typed error immediately,
including `retry_after_seconds`, so a later caller can reschedule rather than
retrying before the server allows it. Invalid headers fall back to backoff.

The timeout applies per attempt; total call time includes attempts and backoff.
Cancellation propagates immediately rather than becoming a retryable failure.
Retries after timeouts or malformed output may produce additional billed model
requests. No conversation history or faulty output is fed into the next attempt.

## Structured logging

`configure_logging()` installs a root JSON handler. Each record contains UTC
timestamp, level, logger, message, and `run_id`. Call it at process entry rather
than per task. Reconfiguration replaces the handler without duplicating logs.

`run_context(run.id)` binds a real ledger run's UUID. A context without an ID
generates one for probes. Contexts nest and restore correctly after failures;
concurrent asyncio tasks retain their own run IDs. Logs outside a run carry
`run_id="-"` for startup events. Records routed through the root handler receive
this field, including third-party records. Independently installed handlers are
outside this configuration.

Provider logs record operation, attempt, retry delay, and error type. They never
include prompts, SQL, results, generated text, request/response bodies, or API
credentials. HTTPX/HTTPcore debug logs are suppressed. Exception logging records
the exception type without dumping its message or traceback. The CLI also
redacts its configured credential strings; custom entry points can pass known
strings via `configure_logging(secrets=[...])`. Callers must still avoid putting
sensitive values in log messages. Application output is separate from logs.

## Provider behavior and limitations

Run `python -m app --provider-demo` for the offline acceptance check. It sends one
plain and one structured request through the real adapter using HTTPX's
`MockTransport`. Fixture responses exercise parsing and validation without a
network connection, real model, database, or credential. Output carries
`mode="offline-fixture"` and a validated structured object. All six INFO log
records share the result's run ID.

`python -m app --provider-live` exercises the same two methods against the
configured service. Live credentials and model availability have not been tested
in the offline provider demo. The offline result demonstrates the interface and validation;
model reasoning quality has not been measured with live models.

References: [Chat Completions API](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create),
[structured output](https://developers.openai.com/api/docs/guides/structured-outputs),
and [HTTPX mock transports](https://www.python-httpx.org/advanced/transports/#mock-transports).
