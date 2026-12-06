"""Provision a dedicated Verity database and load its analytics datasets."""

import argparse
import hashlib
import json
from importlib.resources import files

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb

from app.config import Settings, get_settings
from bench.generate import data_sql, generate
from bench.public_data import (
    CITATION,
    COLUMNS,
    EXPECTED_ROWS,
    LICENSE,
    SOURCE_PAGE,
    csv_from_archive,
    fetch_archive,
    parse_rows,
)

DATA_OWNER = "verity_data_owner"
STATE_OWNER = "verity_owner"
READER = "verity_analytics"
SCHEMAS = ("analytics_synthetic", "analytics_public")
PROVISION_LOCK = 766204093


def _credentials(settings: Settings) -> tuple[str, str, str]:
    values = (settings.admin_database_url, settings.database_url, settings.analytics_database_url)
    if any(value is None for value in values):
        raise ValueError("Configure admin, state, and analytics database URLs before setup")
    urls = tuple(value.get_secret_value() for value in values)
    info = [conninfo_to_dict(url) for url in urls]
    if info[1].get("user") != STATE_OWNER or info[2].get("user") != READER:
        raise ValueError("State/analytics URLs must use verity_owner and verity_analytics")
    if not info[1].get("password") or not info[2].get("password"):
        raise ValueError("State and analytics roles require passwords")
    for key in ("host", "port", "dbname"):
        if len({entry.get(key, "") for entry in info}) != 1:
            raise ValueError("All setup URLs must target the same host, port, and database")
    return urls


def _role(connection, name: str, *, password: str | None = None) -> None:
    exists = connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (name,)).fetchone()
    if not exists:
        statement = sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(name))
        if password is not None:
            statement = sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                sql.Identifier(name), sql.Literal(password)
            )
        connection.execute(statement)
    connection.execute(
        sql.SQL(
            "ALTER ROLE {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS"
        ).format(sql.Identifier(name))
    )
    connection.execute(
        sql.SQL("ALTER ROLE {} {}").format(
            sql.Identifier(name), sql.SQL("NOLOGIN" if password is None else "LOGIN")
        )
    )


def _exists(connection, schema: str) -> bool:
    return bool(
        connection.execute(
            "SELECT 1 FROM information_schema.schemata WHERE schema_name = %s", (schema,)
        ).fetchone()
    )


def _transfer_tables(connection, schema: str) -> None:
    for (table,) in connection.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = %s", (schema,)
    ).fetchall():
        connection.execute(
            sql.SQL("ALTER TABLE {}.{} OWNER TO {}").format(
                sql.Identifier(schema), sql.Identifier(table), sql.Identifier(DATA_OWNER)
            )
        )
    connection.execute(
        sql.SQL("ALTER SCHEMA {} OWNER TO {}").format(
            sql.Identifier(schema), sql.Identifier(DATA_OWNER)
        )
    )


def initialize(settings: Settings, *, synthetic_only: bool = False) -> dict:
    admin_url, state_url, reader_url = _credentials(settings)
    schemas = ("analytics_synthetic",) if synthetic_only else SCHEMAS
    # Fetch and validate before changing any database state.
    if not synthetic_only:
        archive = fetch_archive()
        csv_bytes = csv_from_archive(archive)
        archive_hash = hashlib.sha256(archive).hexdigest()
        csv_hash = hashlib.sha256(csv_bytes).hexdigest()
    with psycopg.connect(admin_url, connect_timeout=5) as connection:
        connection.execute("SELECT pg_advisory_xact_lock(%s)", (PROVISION_LOCK,))
        connection.execute("SET LOCAL timezone = 'UTC'")
        _role(connection, DATA_OWNER)
        _role(connection, STATE_OWNER, password=conninfo_to_dict(state_url)["password"])
        _role(connection, READER, password=conninfo_to_dict(reader_url)["password"])
        database = connection.execute("SELECT current_database()").fetchone()[0]
        connection.execute(
            sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(database))
        )
        connection.execute(
            sql.SQL("REVOKE ALL ON DATABASE {} FROM {}").format(
                sql.Identifier(database), sql.Identifier(READER)
            )
        )
        connection.execute(
            sql.SQL("GRANT CONNECT ON DATABASE {} TO {}, {}").format(
                sql.Identifier(database), sql.Identifier(STATE_OWNER), sql.Identifier(READER)
            )
        )
        connection.execute("REVOKE ALL ON SCHEMA public FROM PUBLIC")
        connection.execute(
            sql.SQL("CREATE SCHEMA IF NOT EXISTS verity AUTHORIZATION {}").format(
                sql.Identifier(STATE_OWNER)
            )
        )
        connection.execute("REVOKE ALL ON SCHEMA verity FROM PUBLIC, verity_analytics")
        connection.execute("""
            CREATE TABLE IF NOT EXISTS verity.dataset_registry (
                dataset_id TEXT PRIMARY KEY, schema_name TEXT NOT NULL UNIQUE,
                description TEXT NOT NULL, row_count BIGINT NOT NULL, metadata JSONB NOT NULL
            )
        """)
        connection.execute("ALTER TABLE verity.dataset_registry OWNER TO verity_owner")

        if not _exists(connection, "analytics_synthetic"):
            dataset = generate(42)
            connection.execute("CREATE SCHEMA analytics_synthetic")
            connection.execute("SET LOCAL search_path TO analytics_synthetic, pg_catalog")
            connection.execute(data_sql(dataset))
            connection.execute(
                """
                INSERT INTO verity.dataset_registry VALUES (%s, %s, %s, %s, %s)
            """,
                (
                    "synthetic_ecommerce",
                    "analytics_synthetic",
                    "Seeded e-commerce, Jan-Jun 2025",
                    sum(dataset.counts().values()),
                    Jsonb({"seed": 42, "version": 1}),
                ),
            )

        if not synthetic_only and not _exists(connection, "analytics_public"):
            connection.execute("CREATE SCHEMA analytics_public")
            connection.execute("SET LOCAL search_path TO analytics_public, pg_catalog")
            connection.execute(files("bench").joinpath("public_schema.sql").read_text("utf-8"))
            statement = sql.SQL("COPY analytics_public.contacts ({}) FROM STDIN").format(
                sql.SQL(", ").join(map(sql.Identifier, COLUMNS))
            )
            count = 0
            with connection.cursor().copy(statement) as copy:
                for row in parse_rows(csv_bytes):
                    copy.write_row((*row[:-1], Jsonb(row[-1])))
                    count += 1
            if count != EXPECTED_ROWS:
                raise ValueError("Public import row count differs from the pinned source")
            connection.execute(
                """
                INSERT INTO analytics_public.source_metadata VALUES (%s,%s,%s,%s,%s,%s,%s)
            """,
                (
                    "uci_bank_marketing",
                    SOURCE_PAGE,
                    CITATION,
                    LICENSE,
                    archive_hash,
                    csv_hash,
                    count,
                ),
            )
            connection.execute(
                "INSERT INTO verity.dataset_registry VALUES (%s,%s,%s,%s,%s)",
                (
                    "uci_bank_marketing",
                    "analytics_public",
                    "UCI complete bank-full.csv",
                    count,
                    Jsonb(
                        {"archive_sha256": archive_hash, "csv_sha256": csv_hash, "license": LICENSE}
                    ),
                ),
            )

        for schema in schemas:
            _transfer_tables(connection, schema)
            connection.execute(
                sql.SQL("REVOKE ALL ON SCHEMA {} FROM PUBLIC, {}").format(
                    sql.Identifier(schema), sql.Identifier(READER)
                )
            )
            connection.execute(
                sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(
                    sql.Identifier(schema), sql.Identifier(READER)
                )
            )
            connection.execute(
                sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA {} FROM PUBLIC, {}").format(
                    sql.Identifier(schema), sql.Identifier(READER)
                )
            )
            connection.execute(
                sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO {}").format(
                    sql.Identifier(schema), sql.Identifier(READER)
                )
            )
            connection.execute(
                sql.SQL(
                    "ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA {} GRANT SELECT ON TABLES TO {}"
                ).format(sql.Identifier(DATA_OWNER), sql.Identifier(schema), sql.Identifier(READER))
            )
        connection.execute("ALTER ROLE verity_analytics CONNECTION LIMIT 5")
        connection.execute("ALTER ROLE verity_analytics SET default_transaction_read_only = on")
        connection.execute("ALTER ROLE verity_analytics SET statement_timeout = '3s'")
        connection.execute("ALTER ROLE verity_analytics SET lock_timeout = '1s'")
        connection.execute(
            "ALTER ROLE verity_analytics SET idle_in_transaction_session_timeout = '10s'"
        )
        connection.execute("ALTER ROLE verity_analytics SET search_path = pg_catalog")
        if not synthetic_only:
            connection.execute("ANALYZE analytics_public.contacts")
        registry = connection.execute(
            "SELECT dataset_id, row_count FROM verity.dataset_registry ORDER BY dataset_id"
        ).fetchall()
    return {"datasets": dict(registry), "reader_role": READER, "statement_timeout": "3s"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--synthetic-only", action="store_true", help="Skip the UCI dataset import")
    args = parser.parse_args(argv)
    try:
        result = initialize(get_settings(), synthetic_only=args.synthetic_only)
    except (ValueError, psycopg.Error) as exc:
        print(f"Dataset setup failed ({type(exc).__name__}); credentials are omitted.")
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
