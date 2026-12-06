"""Real PostgreSQL acceptance checks, using the restricted role's own login."""

import argparse
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import psycopg

from app.config import Settings, get_settings
from bench.database import READER
from bench.ground_truth import CHECKS
from bench.public_data import ARCHIVE_SHA256, CSV_SHA256, EXPECTED_ROWS

DENIED_STATEMENTS = {
    "insert": "INSERT INTO analytics_synthetic.regions VALUES (-1, 'denied', 'UTC')",
    "update": "UPDATE analytics_synthetic.orders SET total_cents = total_cents WHERE id = 1",
    "delete": "DELETE FROM analytics_synthetic.orders WHERE id = -1",
    "truncate": "TRUNCATE analytics_synthetic.orders CASCADE",
    "create_analytics_table": "CREATE TABLE analytics_synthetic.permission_probe (id int)",
    "create_public_table": "CREATE TABLE public.permission_probe (id int)",
    "create_schema": "CREATE SCHEMA permission_probe",
    "create_temp_table": "CREATE TEMP TABLE permission_probe (id int)",
    "read_state": "SELECT * FROM verity.dataset_registry",
    "become_data_owner": "SET ROLE verity_data_owner",
    "become_admin": "SET ROLE postgres",
    "public_write": "DELETE FROM analytics_public.contacts WHERE source_row = -1",
}


def assert_denied(connection, statement: str) -> str:
    # Even an incorrectly privileged role cannot leave a probe's changes behind.
    try:
        with connection.transaction(force_rollback=True):
            connection.execute(statement)
    except psycopg.errors.InsufficientPrivilege as exc:
        return exc.sqlstate
    raise AssertionError("Read-only role unexpectedly allowed a prohibited operation")


def validate(settings: Settings) -> dict:
    if settings.analytics_database_url is None:
        raise ValueError("Configure VERITY_ANALYTICS_DATABASE_URL")
    with psycopg.connect(
        settings.analytics_database_url.get_secret_value(), autocommit=True, connect_timeout=5
    ) as connection:
        connection.execute("SET timezone = 'UTC'")
        role = connection.execute("SELECT current_user").fetchone()[0]
        if role != READER:
            raise AssertionError("Acceptance checks must log in as verity_analytics")
        flags = connection.execute("""
            SELECT rolsuper, rolcreatedb, rolcreaterole, rolinherit, rolreplication, rolbypassrls
            FROM pg_roles WHERE rolname = current_user
        """).fetchone()
        if any(flags):
            raise AssertionError("Analytics role has elevated role attributes")
        memberships = connection.execute("""
            SELECT COUNT(*) FROM pg_auth_members
            WHERE member = (SELECT oid FROM pg_roles WHERE rolname = current_user)
        """).fetchone()[0]
        if memberships:
            raise AssertionError("Analytics role must not inherit another role's privileges")
        timeout = connection.execute("SHOW statement_timeout").fetchone()[0]
        readonly_default = connection.execute("SHOW default_transaction_read_only").fetchone()[0]
        if timeout != "3s" or readonly_default != "on":
            raise AssertionError("Expected read-only transactions and a three-second timeout")

        truths = {}
        for check in CHECKS:
            rows = tuple(connection.execute(check.sql).fetchall())
            if rows != check.expected:
                raise AssertionError(f"Ground-truth check failed: {check.name}")
            truths[check.name] = {
                "passed": True,
                "rows": [
                    [str(value) if isinstance(value, Decimal) else value for value in row]
                    for row in rows
                ],
            }

        metadata = connection.execute("""
            SELECT archive_sha256, csv_sha256, row_count
            FROM analytics_public.source_metadata WHERE dataset_id = 'uci_bank_marketing'
        """).fetchone()
        if metadata != (ARCHIVE_SHA256, CSV_SHA256, EXPECTED_ROWS):
            raise AssertionError("Public dataset provenance does not match the pinned source")
        row = connection.execute("""
            SELECT COUNT(*), COUNT(DISTINCT source_row), MIN(source_row), MAX(source_row),
                   COUNT(*) FILTER (WHERE subscribed), COUNT(*) FILTER (WHERE job IS NULL),
                   COUNT(*) FILTER (WHERE education IS NULL),
                   COUNT(*) FILTER (WHERE contact_method IS NULL),
                   COUNT(*) FILTER (WHERE days_since_previous_contact IS NULL),
                   MIN(balance_eur), MAX(balance_eur)
            FROM analytics_public.contacts
        """).fetchone()
        if row[:4] != (EXPECTED_ROWS, EXPECTED_ROWS, 2, EXPECTED_ROWS + 1):
            raise AssertionError("Public import dropped or duplicated source row positions")
        normalization_errors = connection.execute("""
            SELECT COUNT(*) FROM analytics_public.contacts
            WHERE (job IS NULL) <> (raw->>'job' = 'unknown')
               OR (education IS NULL) <> (raw->>'education' = 'unknown')
               OR (contact_method IS NULL) <> (raw->>'contact' = 'unknown')
               OR (days_since_previous_contact IS NULL) <> (raw->>'pdays' = '-1')
        """).fetchone()[0]
        if normalization_errors:
            raise AssertionError("Public data normalization differs from the preserved raw values")
        profile = dict(
            zip(
                (
                    "rows",
                    "unique_source_rows",
                    "first_source_row",
                    "last_source_row",
                    "subscribed",
                    "unknown_job",
                    "unknown_education",
                    "unknown_contact",
                    "not_previously_contacted",
                    "minimum_balance_eur",
                    "maximum_balance_eur",
                ),
                row,
                strict=True,
            )
        )

        # Turn off the transaction default to prove ACLs themselves deny writes.
        connection.execute("SET default_transaction_read_only = off")
        denials = {
            name: assert_denied(connection, statement)
            for name, statement in DENIED_STATEMENTS.items()
        }
        try:
            connection.execute("SELECT pg_sleep(4)")
        except psycopg.errors.QueryCanceled as exc:
            timeout_sqlstate = exc.sqlstate
        else:
            raise AssertionError("Statement timeout failed to cancel pg_sleep")
        version = connection.execute("SHOW server_version").fetchone()[0]

    return {
        "passed": True,
        "checked_at": datetime.now(UTC).isoformat(),
        "postgresql_version": version,
        "authenticated_role": role,
        "statement_timeout": timeout,
        "default_transaction_read_only": readonly_default,
        "ground_truth_checks": truths,
        "public_dataset": profile,
        "public_archive_sha256": ARCHIVE_SHA256,
        "public_csv_sha256": CSV_SHA256,
        "prohibited_operations_sqlstate": denials,
        "timeout_sqlstate": timeout_sqlstate,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(".local/validation/database.json"))
    args = parser.parse_args(argv)
    try:
        report = validate(get_settings())
    except (ValueError, AssertionError, psycopg.Error) as exc:
        print(f"Database validation failed ({type(exc).__name__}); credentials are omitted.")
        return 1
    rendered = json.dumps(report, indent=2) + "\n"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
