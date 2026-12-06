import asyncio
import json

import httpx
import pytest
from pydantic import Field, SecretStr, create_model

from app.cache import TextCache, model_cache, schema_cache
from app.config import Settings
from app.datasets import get_dataset
from app.models import NarrativeDraft
from app.providers import ChatCompletionProvider, MalformedOutputError
from app.schema import ColumnSchema, SchemaDescription, SchemaError, SchemaInspector, TableSchema


@pytest.fixture(autouse=True)
def empty_caches():
    model_cache.clear()
    schema_cache.clear()
    yield
    model_cache.clear()
    schema_cache.clear()


def test_cache_enforces_ttl_lru_size_and_reset():
    now = [0]
    cache = TextCache(max_entries=2, ttl_seconds=3, max_value_bytes=4, clock=lambda: now[0])
    cache.put("a", "a")
    cache.put("b", "b")
    assert cache.get("a") == "a"
    cache.put("c", "c")
    assert cache.get("b") is None
    cache.put("oversized", "ééé")
    assert cache.get("oversized") is None and cache.get("c") == "c"
    now[0] = 3
    assert cache.get("a") is None and cache.get("c") is None
    cache.put("fresh", "yes")
    cache.clear()
    assert cache.get("fresh") is None


def test_schema_cache_detaches_copies_and_scopes_to_source_and_dataset(monkeypatch):
    calls = []

    def inspect(self, dataset):
        calls.append(dataset.id)
        if len(calls) == 1:
            raise SchemaError("Unavailable")
        return SchemaDescription(
            dataset=dataset.id,
            schema_name=dataset.schema,
            definitions=dataset.description,
            tables=[
                TableSchema(
                    name="test", columns=[ColumnSchema(name="id", data_type="int", nullable=False)]
                )
            ],
        )

    monkeypatch.setattr(SchemaInspector, "_inspect", inspect)
    url = SecretStr("postgresql://user:a@host/db")
    source = SchemaInspector(url, cache=True)
    dataset = get_dataset("synthetic_ecommerce")
    with pytest.raises(SchemaError):
        source.inspect(dataset)
    first = source.inspect(dataset)
    first.tables[0].columns.clear()
    assert SchemaInspector(url, cache=True).inspect(dataset).tables[0].columns[0].name == "id"
    assert len(calls) == 2
    source.inspect(get_dataset("uci_bank_marketing"))
    SchemaInspector(SecretStr("postgresql://user:b@host/db"), cache=True).inspect(dataset)
    SchemaInspector(url).inspect(dataset)
    assert len(calls) == 5


def test_model_cache_is_shared_by_scope_and_requires_valid_output():
    requests = []

    def respond(request):
        requests.append(request)
        content = (
            "invalid" if len(requests) == 1 else json.dumps({"text": "Result", "caveats": ["one"]})
        )
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": {"content": content}}]}
        )

    async def call(
        *,
        purpose="analyst",
        prompt="question",
        system="instruction",
        output=NarrativeDraft,
        **settings,
    ):
        options = dict(
            model_api_key="first",
            model_base_url="https://cache.invalid/v1",
            model_name="baseline",
            model_max_attempts=1,
        )
        async with ChatCompletionProvider(
            Settings(_env_file=None, **(options | settings)),
            transport=httpx.MockTransport(respond),
            purpose=purpose,
        ) as provider:
            return await provider.structured(prompt, output, system_prompt=system)

    async def run():
        with pytest.raises(MalformedOutputError):
            await call()
        first = await call()
        first.caveats.append("mutated")
        assert (await call()).caveats == ["one"]
        assert len(requests) == 2
        await call(model_api_key="second")
        await call(model_base_url="https://another.invalid/v1")
        await call(model_name="judge-model")
        await call(purpose="judge")
        await call(prompt="different question")
        await call(system="different instruction")
        changed_schema = create_model(
            "NarrativeDraft", __base__=NarrativeDraft, text=(str, Field(max_length=50))
        )
        await call(output=changed_schema)
        await call(purpose=None)
        await call(purpose=None)
        assert len(requests) == 11

    asyncio.run(run())
