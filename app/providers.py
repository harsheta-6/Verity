import asyncio
import json
import logging
import math
import random
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any, Protocol, Self, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from app.cache import model_cache, secret_scope
from app.config import Settings

T = TypeVar("T", bound=BaseModel)
logger = logging.getLogger(__name__)


class ProviderError(RuntimeError):
    """Public failures never include request bodies, credentials, or model output."""

    message = "Model provider failed."
    retryable = False

    def __init__(self, *, attempts: int = 1, retry_after_seconds: float | None = None) -> None:
        super().__init__(self.message)
        self.attempts = attempts
        self.retry_after_seconds = retry_after_seconds


class ProviderConfigurationError(ProviderError):
    message = "Configure VERITY_MODEL_API_KEY before making a live provider call."


class RateLimitError(ProviderError):
    message = "Model provider rate limit reached. Try again later."
    retryable = True


class MalformedOutputError(ProviderError):
    message = "Model returned invalid structured output. Retry or check the model's schema support."
    retryable = True


class ProviderTimeoutError(ProviderError):
    message = "Model provider request timed out. Retry or check the provider's availability."
    retryable = True


class ProviderUnavailableError(ProviderError):
    message = "Model provider is temporarily unavailable."
    retryable = True


class ProviderAuthenticationError(ProviderError):
    message = "Model provider rejected the API credential or its permissions."


class ProviderRequestError(ProviderError):
    message = "Model provider rejected the request. Check endpoint, model, and schema support."


class ProviderRefusalError(ProviderError):
    message = "Model provider declined the request."


class ModelProvider(Protocol):
    async def complete(self, prompt: str, *, system_prompt: str | None = None) -> str: ...

    async def structured(
        self, prompt: str, output_model: type[T], *, system_prompt: str | None = None
    ) -> T: ...


def _retry_after(response: httpx.Response) -> float | None:
    value = response.headers.get("retry-after")
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
            if when.tzinfo is None:
                when = when.replace(tzinfo=UTC)
            seconds = (when - datetime.now(UTC)).total_seconds()
        except (ValueError, TypeError, OverflowError):
            return None
    return max(0.0, seconds) if math.isfinite(seconds) else None


class ChatCompletionProvider:
    """Use as an async context manager; JSON Schema responses are validated locally.

    Strict provider mode is disabled for contracts with optional/default fields
    and constraints outside the provider's supported schema subset.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        purpose: str | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        random_value: Callable[[], float] = random.random,
    ) -> None:
        if settings.model_api_key is None:
            raise ProviderConfigurationError(attempts=0)
        self._settings = settings
        self._cache_scope = (
            (
                str(settings.model_base_url),
                purpose,
                secret_scope(settings.model_api_key.get_secret_value()),
            )
            if purpose is not None
            else None
        )
        self._sleep = sleep
        self._random_value = random_value
        self._client = httpx.AsyncClient(
            base_url=str(settings.model_base_url).rstrip("/") + "/",
            headers={"Authorization": f"Bearer {settings.model_api_key.get_secret_value()}"},
            timeout=settings.model_timeout_seconds,
            follow_redirects=False,
            transport=transport,
        )

    async def __aenter__(self) -> Self:
        return self

    @property
    def model_name(self) -> str:
        return self._settings.model_name

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def complete(self, prompt: str, *, system_prompt: str | None = None) -> str:
        result = await self._generate(prompt, system_prompt=system_prompt)
        return result

    async def structured(
        self, prompt: str, output_model: type[T], *, system_prompt: str | None = None
    ) -> T:
        if not isinstance(output_model, type) or not issubclass(output_model, BaseModel):
            raise TypeError("output_model must be a Pydantic model class")
        result = await self._generate(
            prompt, system_prompt=system_prompt, output_model=output_model
        )
        return result

    async def _generate(
        self,
        prompt: str,
        *,
        system_prompt: str | None,
        output_model: type[T] | None = None,
    ) -> Any:
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("prompt must be non-blank text")
        if system_prompt is not None and (
            not isinstance(system_prompt, str) or not system_prompt.strip()
        ):
            raise ValueError("system_prompt must be non-blank text when supplied")
        messages = []
        instructions = system_prompt or "You are Verity's analysis assistant."
        if output_model is not None:
            instructions += " Return only JSON matching the supplied schema, without markdown."
        messages.append({"role": "system", "content": instructions})
        messages.append({"role": "user", "content": prompt})
        payload = {"model": self._settings.model_name, "messages": messages}
        if output_model is not None:
            schema_name = re.sub(r"[^a-zA-Z0-9_-]", "_", output_model.__name__)[:64]
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": schema_name,
                    "strict": False,
                    "schema": output_model.model_json_schema(),
                },
            }

        operation = "structured" if output_model is not None else "complete"
        cache_key = None
        if self._cache_scope is not None:
            payload_hash = secret_scope(json.dumps(payload, sort_keys=True, separators=(",", ":")))
            cache_key = self._cache_scope + (operation, payload_hash)
            cached = model_cache.get(cache_key)
            if cached is not None:
                try:
                    return output_model.model_validate_json(cached) if output_model else cached
                except ValidationError:
                    # A locally changed validator must be able to reject an older entry.
                    pass
        for attempt in range(1, self._settings.model_max_attempts + 1):
            context = {
                "operation": operation,
                "attempt": attempt,
                "max_attempts": self._settings.model_max_attempts,
            }
            logger.info("provider.request.started", extra=context)
            try:
                text = await self._request_once(payload)
                result = (
                    output_model.model_validate_json(text) if output_model is not None else text
                )
            except ValidationError:
                error = MalformedOutputError()
            except ProviderError as exc:
                error = exc
            else:
                logger.info("provider.request.completed", extra=context)
                if cache_key is not None:
                    model_cache.put(cache_key, text)
                return result

            error.attempts = attempt
            delay = min(8.0, 0.5 * 2 ** (attempt - 1) * (1.0 + self._random_value()))
            if error.retry_after_seconds is not None:
                delay = max(delay, error.retry_after_seconds)
            failure_context = context | {"error_type": type(error).__name__}
            if not error.retryable or attempt == self._settings.model_max_attempts or delay > 8.0:
                logger.error("provider.request.failed", extra=failure_context)
                raise error from None
            logger.warning(
                "provider.request.retrying", extra=failure_context | {"retry_in_seconds": delay}
            )
            await self._sleep(delay)
        raise AssertionError("Validated settings must allow at least one attempt")

    async def _request_once(self, payload: dict) -> str:
        try:
            async with asyncio.timeout(self._settings.model_timeout_seconds):
                response = await self._client.post("chat/completions", json=payload)
        except (httpx.TimeoutException, TimeoutError):
            raise ProviderTimeoutError() from None
        except httpx.TransportError:
            raise ProviderUnavailableError() from None

        if response.status_code == 429:
            raise RateLimitError(retry_after_seconds=_retry_after(response))
        if response.status_code in {401, 403}:
            raise ProviderAuthenticationError()
        if response.status_code in {408, 409} or response.status_code >= 500:
            raise ProviderUnavailableError(retry_after_seconds=_retry_after(response))
        if not 200 <= response.status_code < 300:
            raise ProviderRequestError()
        try:
            data = response.json()
            choice = data["choices"][0]
            message = choice["message"]
            if message.get("refusal") or choice.get("finish_reason") == "content_filter":
                raise ProviderRefusalError()
            if choice["finish_reason"] != "stop":
                raise MalformedOutputError()
            text = message["content"]
            if not isinstance(text, str) or not text.strip():
                raise MalformedOutputError()
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise MalformedOutputError() from None
        return text
