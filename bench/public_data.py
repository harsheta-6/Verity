"""Fetch and parse the complete UCI Bank Marketing bank-full.csv dataset."""

import argparse
import csv
import hashlib
import io
import json
import zipfile
from pathlib import Path

import httpx

SOURCE_URL = "https://archive.ics.uci.edu/static/public/222/bank%2Bmarketing.zip"
SOURCE_PAGE = "https://archive.ics.uci.edu/dataset/222/bank+marketing"
CITATION = "Moro, S., Rita, P., & Cortez, P. (2014). Bank Marketing. UCI. doi:10.24432/C5K306"
LICENSE = "CC BY 4.0"
ARCHIVE_SHA256 = "e0bf5f5de5b846e2f18e9d90606637267d46dfa260e0f17bb12e605db5efbeb4"
CSV_SHA256 = "d1513ec63b385506f7cfce9f2c5caa9fe99e7ba4e8c3fa264b3aaf0f849ed32d"
EXPECTED_ROWS = 45_211
HEADERS = (
    "age",
    "job",
    "marital",
    "education",
    "default",
    "balance",
    "housing",
    "loan",
    "contact",
    "day",
    "month",
    "duration",
    "campaign",
    "pdays",
    "previous",
    "poutcome",
    "y",
)
COLUMNS = (
    "source_row",
    "age",
    "job",
    "marital",
    "education",
    "credit_default",
    "balance_eur",
    "housing_loan",
    "personal_loan",
    "contact_method",
    "contact_day",
    "contact_month",
    "duration_seconds",
    "campaign_contacts",
    "days_since_previous_contact",
    "previous_contacts",
    "previous_outcome",
    "subscribed",
    "raw",
)


def fetch_archive(path: Path = Path("data/raw/bank-marketing.zip")) -> bytes:
    if path.exists():
        content = path.read_bytes()
    else:
        response = httpx.get(SOURCE_URL, follow_redirects=True, timeout=60)
        response.raise_for_status()
        content = response.content
        if ARCHIVE_SHA256 and hashlib.sha256(content).hexdigest() != ARCHIVE_SHA256:
            raise ValueError("Public dataset checksum mismatch")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as handle:
            handle.write(content)
    if ARCHIVE_SHA256 and hashlib.sha256(content).hexdigest() != ARCHIVE_SHA256:
        raise ValueError("Cached public dataset checksum mismatch")
    return content


def csv_from_archive(content: bytes) -> bytes:
    # Read selected members in memory; never extract paths supplied by the archive.
    with zipfile.ZipFile(io.BytesIO(content)) as outer:
        with zipfile.ZipFile(io.BytesIO(outer.read("bank.zip"))) as inner:
            content = inner.read("bank-full.csv")
    if hashlib.sha256(content).hexdigest() != CSV_SHA256:
        raise ValueError("Public CSV checksum mismatch")
    return content


def _nullable(value: str) -> str | None:
    return None if value.strip() in ("", "unknown") else value.strip()


def _boolean(value: str, *, required: bool = False) -> bool | None:
    normalized = _nullable(value)
    if normalized is None and not required:
        return None
    if normalized not in ("yes", "no"):
        raise ValueError("Invalid binary category in public dataset")
    return normalized == "yes"


def parse_rows(content: bytes):
    reader = csv.DictReader(io.StringIO(content.decode("utf-8-sig")), delimiter=";")
    if tuple(reader.fieldnames or ()) != HEADERS:
        raise ValueError("Unexpected public dataset CSV header")
    for source_row, raw in enumerate(reader, start=2):
        if None in raw or any(value is None for value in raw.values()):
            raise ValueError(f"Incorrect field count at source row {source_row}")
        pdays = int(raw["pdays"])
        if pdays < -1:
            raise ValueError(f"Invalid contact-history sentinel at source row {source_row}")
        yield (
            source_row,
            int(raw["age"]),
            _nullable(raw["job"]),
            _nullable(raw["marital"]),
            _nullable(raw["education"]),
            _boolean(raw["default"]),
            int(raw["balance"]),
            _boolean(raw["housing"]),
            _boolean(raw["loan"]),
            _nullable(raw["contact"]),
            int(raw["day"]),
            raw["month"],
            int(raw["duration"]),
            int(raw["campaign"]),
            None if pdays == -1 else pdays,
            int(raw["previous"]),
            _nullable(raw["poutcome"]),
            _boolean(raw["y"], required=True),
            raw,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download and validate the UCI public CSV")
    parser.add_argument("--cache", type=Path, default=Path("data/raw/bank-marketing.zip"))
    args = parser.parse_args(argv)
    archive = fetch_archive(args.cache)
    content = csv_from_archive(archive)
    count = sum(1 for _ in parse_rows(content))
    if count != EXPECTED_ROWS:
        raise ValueError("Unexpected public dataset row count")
    print(
        json.dumps(
            {
                "dataset": "uci_bank_marketing",
                "rows": count,
                "archive_sha256": hashlib.sha256(archive).hexdigest(),
                "csv_sha256": hashlib.sha256(content).hexdigest(),
                "license": LICENSE,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
