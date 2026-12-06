import json
import logging

import psycopg
from pydantic import Field, SecretStr

from app.cache import schema_cache, secret_scope
from app.datasets import Dataset
from app.models import Contract

logger = logging.getLogger(__name__)


class SchemaError(RuntimeError):
    pass


class ColumnSchema(Contract):
    name: str
    data_type: str
    nullable: bool


class ForeignKeySchema(Contract):
    columns: list[str]
    target_table: str
    target_columns: list[str]


class TableSchema(Contract):
    name: str
    columns: list[ColumnSchema]
    primary_key: list[str] = Field(default_factory=list)
    unique_keys: list[list[str]] = Field(default_factory=list)
    foreign_keys: list[ForeignKeySchema] = Field(default_factory=list)


class SchemaDescription(Contract):
    dataset: str
    schema_name: str
    definitions: str
    tables: list[TableSchema]

    def prompt_text(self) -> str:
        return json.dumps(self.model_dump(mode="json"), separators=(",", ":"))


class SchemaInspector:
    def __init__(self, analytics_url: SecretStr, *, cache: bool = False) -> None:
        self._url = analytics_url
        self._cache_scope = secret_scope(analytics_url.get_secret_value()) if cache else None

    def inspect(self, dataset: Dataset) -> SchemaDescription:
        key = (self._cache_scope, dataset)
        if self._cache_scope is not None and (cached := schema_cache.get(key)) is not None:
            return SchemaDescription.model_validate_json(cached)
        description = self._inspect(dataset)
        if self._cache_scope is not None:
            schema_cache.put(key, description.model_dump_json())
        return description

    def _inspect(self, dataset: Dataset) -> SchemaDescription:
        try:
            with psycopg.connect(self._url.get_secret_value(), connect_timeout=5) as connection:
                if connection.execute("SELECT current_user").fetchone()[0] != "verity_analytics":
                    raise SchemaError("Schema inspection requires the analytics login")
                columns = connection.execute(
                    """
                    SELECT table_name, column_name, data_type, is_nullable = 'YES'
                    FROM information_schema.columns
                    WHERE table_schema = %s AND table_name = ANY(%s)
                    ORDER BY table_name, ordinal_position
                """,
                    (dataset.schema, list(dataset.tables)),
                ).fetchall()
                constraints = connection.execute(
                    """
                    SELECT src.relname, c.contype,
                        ARRAY(SELECT a.attname FROM unnest(c.conkey) WITH ORDINALITY k(num, pos)
                              JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.num
                              ORDER BY k.pos), dst.relname,
                        ARRAY(SELECT a.attname FROM unnest(c.confkey) WITH ORDINALITY k(num, pos)
                              JOIN pg_attribute a ON a.attrelid=c.confrelid AND a.attnum=k.num
                              ORDER BY k.pos)
                    FROM pg_constraint c JOIN pg_class src ON src.oid=c.conrelid
                    JOIN pg_namespace ns ON ns.oid=src.relnamespace
                    LEFT JOIN pg_class dst ON dst.oid=c.confrelid
                    WHERE ns.nspname=%s AND src.relname=ANY(%s) AND c.contype IN ('p','u','f')
                    ORDER BY src.relname, c.conname
                """,
                    (dataset.schema, list(dataset.tables)),
                ).fetchall()
        except psycopg.Error:
            raise SchemaError("Schema inspection failed") from None
        tables = {}
        for table, column, data_type, nullable in columns:
            tables.setdefault(table, TableSchema(name=table, columns=[])).columns.append(
                ColumnSchema(name=column, data_type=data_type, nullable=nullable)
            )
        if set(tables) != set(dataset.tables):
            raise SchemaError("Dataset tables are missing or inaccessible")
        for table, kind, local_columns, target, target_columns in constraints:
            if kind == "p":
                tables[table].primary_key = local_columns
            elif kind == "u":
                tables[table].unique_keys.append(local_columns)
            elif target in dataset.tables:
                tables[table].foreign_keys.append(
                    ForeignKeySchema(
                        columns=local_columns, target_table=target, target_columns=target_columns
                    )
                )
        logger.info("schema.inspected")
        return SchemaDescription(
            dataset=dataset.id,
            schema_name=dataset.schema,
            definitions=dataset.description,
            tables=[tables[name] for name in sorted(tables)],
        )
