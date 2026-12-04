"""Phase 0 acceptance check with explicit offline-fixture and live modes."""

import json

import httpx
from pydantic import StrictBool

from app.config import Settings
from app.models import Contract, NonBlankText
from app.providers import ChatCompletionProvider, ModelProvider


class ProviderProbe(Contract):
    message: NonBlankText
    ready: StrictBool


def _offline_response(request: httpx.Request) -> httpx.Response:
    """Fixtures exercise the real HTTP adapter and validation, without a model."""
    body = json.loads(request.content)
    content = "Verity provider foundation is ready."
    if "response_format" in body:
        content = json.dumps({"message": content, "ready": True})
    return httpx.Response(
        200,
        json={"choices": [{"message": {"content": content}, "finish_reason": "stop"}]},
    )


async def _probe(provider: ModelProvider) -> dict:
    completion = await provider.complete("Reply with one short sentence confirming readiness.")
    structured = await provider.structured(
        "Return a short readiness message and ready=true.", ProviderProbe
    )
    return {"completion": completion, "structured": structured.model_dump(mode="json")}


async def run_provider_demo(settings: Settings, *, live: bool = False) -> dict:
    transport = None
    if not live:
        # Override any local credentials and endpoint. MockTransport cannot send
        # network requests, so this mode cannot accidentally incur model charges.
        settings = Settings(
            **(
                settings.model_dump()
                | {
                    "model_api_key": "offline-demo-not-a-real-key",
                    "model_base_url": "https://provider.invalid/v1",
                    "model_name": "offline-fixture",
                }
            )
        )
        transport = httpx.MockTransport(_offline_response)
    async with ChatCompletionProvider(settings, transport=transport) as provider:
        return await _probe(provider)
