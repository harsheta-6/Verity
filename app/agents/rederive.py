import asyncio
import json
from uuid import UUID

from app.async_tasks import complete_on_cancel
from app.datasets import Dataset
from app.models import QueryRecord, QueryRole, SqlDraft
from app.providers import ModelProvider
from app.sandbox.executor import SandboxedExecutor
from app.schema import SchemaDescription

SYSTEM = """Independently derive a PostgreSQL SELECT for the question using only the supplied
schema and metric definitions. No other analyst's SQL, answer, results or verdict is available.
Reason from the question, choose the correct entity grain and denominator, pre-aggregate before
one-to-many joins, and use explicit UTC period boundaries. Return structured SQL only.
Follow the dataset boundary and the ordinary SELECT subset: no writes, settings, locking,
recursive CTEs, set operations, table functions or arbitrary functions. Do not infer causes.
Use SELECT NULL AS data_unavailable when the answer needs information outside this dataset.
Use SELECT NULL AS clarification_required when the question lacks a necessary metric or scope.
"""


class Rederiver:
    def __init__(self, provider: ModelProvider, executor: SandboxedExecutor) -> None:
        self.provider, self.executor = provider, executor

    async def derive(
        self, question: str, dataset: Dataset, schema: SchemaDescription, run_id: UUID
    ) -> QueryRecord:
        if schema.dataset != dataset.id or schema.schema_name != dataset.schema:
            raise ValueError("Re-derivation schema does not match the dataset")
        draft = await self.provider.structured(
            json.dumps({"question": question, "schema": schema.model_dump(mode="json")}),
            SqlDraft,
            system_prompt=SYSTEM,
        )
        return await complete_on_cancel(
            asyncio.to_thread(
                self.executor.execute, draft.sql, dataset, run_id, role=QueryRole.REDERIVED
            )
        )
