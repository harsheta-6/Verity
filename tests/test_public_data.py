"""CSV normalization and provenance boundaries, without network access."""

import csv
import io
from pathlib import Path

import pytest

from bench import public_data
from bench.public_data import COLUMNS, HEADERS, parse_rows


def csv_content(**changes):
    raw = (
        dict(
            zip(
                HEADERS,
                (
                    "42",
                    "unknown",
                    "married",
                    "unknown",
                    "no",
                    "-120",
                    "yes",
                    "no",
                    "unknown",
                    "5",
                    "may",
                    "0",
                    "2",
                    "-1",
                    "0",
                    "unknown",
                    "no",
                ),
                strict=True,
            )
        )
        | changes
    )
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=HEADERS, delimiter=";")
    writer.writeheader()
    writer.writerow(raw)
    return output.getvalue().encode("utf-8")


def test_unknown_values_are_null_sentinel_is_preserved_and_negative_balance_is_valid():
    rows = list(parse_rows(csv_content()))
    assert len(rows) == 1
    row = dict(zip(COLUMNS, rows[0], strict=True))
    assert row["source_row"] == 2
    for column in (
        "job",
        "education",
        "contact_method",
        "previous_outcome",
        "days_since_previous_contact",
    ):
        assert row[column] is None
    assert row["balance_eur"] == -120
    assert row["duration_seconds"] == 0
    assert row["housing_loan"] is True
    assert row["credit_default"] is False
    assert row["subscribed"] is False
    assert row["raw"]["pdays"] == "-1"
    assert row["raw"]["job"] == "unknown"


def test_repeated_rows_are_preserved_with_different_source_positions():
    lines = csv_content().decode().splitlines()
    rows = list(parse_rows(("\n".join([*lines, lines[1]]) + "\n").encode()))
    assert len(rows) == 2
    assert [row[0] for row in rows] == [2, 3]
    assert rows[0][-1] == rows[1][-1]


def test_quoted_delimiters_and_utf8_survive_in_raw_values():
    raw = list(parse_rows(csv_content(job="services; café")))[0][-1]
    assert raw["job"] == "services; café"


@pytest.mark.parametrize(
    "changes", [{"default": "maybe"}, {"y": "unknown"}, {"age": "NaN"}, {"pdays": "-2"}]
)
def test_malformed_categories_numbers_and_sentinels_are_rejected(changes):
    with pytest.raises(ValueError):
        list(parse_rows(csv_content(**changes)))


def test_unexpected_headers_or_field_counts_are_rejected():
    with pytest.raises(ValueError, match="header"):
        list(parse_rows(b"wrong;header\n1;2\n"))
    with pytest.raises(ValueError, match="field count"):
        list(parse_rows(csv_content() + b"1;2\n"))


def test_corrupt_cached_archive_is_rejected_without_a_request(tmp_path, monkeypatch):
    target = tmp_path / "source.zip"
    target.write_bytes(b"corrupt")
    monkeypatch.setattr(
        public_data.httpx, "get", lambda *a, **kw: pytest.fail("Unexpected network")
    )
    with pytest.raises(ValueError, match="checksum"):
        public_data.fetch_archive(target)


def test_wrong_download_is_not_cached(tmp_path, monkeypatch):
    class Response:
        content = b"not the pinned archive"

        def raise_for_status(self):
            pass

    target = tmp_path / "source.zip"
    monkeypatch.setattr(public_data.httpx, "get", lambda *a, **kw: Response())
    with pytest.raises(ValueError, match="checksum"):
        public_data.fetch_archive(target)
    assert not target.exists()


def test_ground_truth_dictionary_covers_every_synthetic_column():
    # Keep the human field reference aligned when a future schema adds columns.
    import sqlite3

    from bench.generate import schema_sql

    dictionary = Path("docs/data-dictionary.md").read_text(encoding="utf-8")
    with sqlite3.connect(":memory:") as connection:
        connection.executescript(schema_sql())
        for table in ("regions", "customers", "products", "orders", "order_items", "refunds"):
            assert f"`{table}`" in dictionary
            section = dictionary.split(f"### `{table}`", 1)[1].split("\n### ", 1)[0]
            for column in connection.execute(f"PRAGMA table_info({table})"):
                assert f"`{column[1]}`" in section
