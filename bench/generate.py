"""Seeded e-commerce data with exact planted signals, exported as loadable SQL.

Run: python -m bench.generate --output data/generated/synthetic.sql
No database connection is opened, and existing output files are never replaced.
"""

import argparse
import calendar
import json
import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path
from typing import Literal

DEFAULT_SEED = 42
SCHEMA_NAME = "analytics_synthetic"
ORDERS_PER_REGION_MONTH = 80
REGIONS = (
    ("North", "America/Chicago"),
    ("South", "America/New_York"),
    ("East", "America/New_York"),
    ("West", "America/Los_Angeles"),
)
# Fixed business targets, independent of the seed used for individual baskets.
# Rows are Jan-Jun 2025; columns follow REGIONS. Revenue is completed order value
# after line discounts, before refunds, excluding pending/cancelled orders.
MONTHLY_REGION_REVENUE_CENTS = (
    (2_400_000, 1_800_000, 2_000_000, 2_000_000),
    (2_520_000, 1_890_000, 2_100_000, 2_100_000),
    (2_640_000, 1_980_000, 2_200_000, 2_200_000),
    (2_760_000, 2_070_000, 2_300_000, 2_300_000),
    (2_880_000, 2_160_000, 2_400_000, 2_400_000),
    (3_000_000, 2_250_000, 2_500_000, 1_800_000),
)
CATALOGUE = (
    ("NOTEBOOK", "Notebook", "stationery", 499),
    ("PEN_SET", "Pen set", "stationery", 899),
    ("MUG", "Ceramic mug", "home", 1499),
    ("BOTTLE", "Water bottle", "outdoors", 2499),
    ("TOTE", "Canvas tote", "accessories", 1999),
    ("LAMP", "Desk lamp", "home", 4999),
    ("KEYBOARD", "Keyboard", "electronics", 7999),
    ("MOUSE", "Wireless mouse", "electronics", 3999),
    ("BACKPACK", "Daypack", "outdoors", 6999),
    ("HOODIE", "Cotton hoodie", "apparel", 5999),
    ("SHIRT", "Cotton shirt", "apparel", 2999),
    ("EARBUDS", "Wireless earbuds", "electronics", 12900),
    ("CHARGER", "USB charger", "electronics", 3499),
    ("TOWEL", "Travel towel", "outdoors", 2199),
    ("CUSHION", "Cushion", "home", 2799),
    ("SOCKS", "Socks pack", "apparel", 1299),
)
SqlValue = str | int | bool | None
Row = dict[str, SqlValue]


@dataclass
class SyntheticDataset:
    seed: int
    tables: dict[str, list[Row]]

    def counts(self) -> dict[str, int]:
        return {name: len(rows) for name, rows in self.tables.items()}


def schema_sql() -> str:
    return files("bench").joinpath("schema.sql").read_text(encoding="utf-8")


def _customers(rng: random.Random) -> tuple[list[Row], dict[tuple[int, str], list[int]]]:
    rows = []
    groups = {}
    first_names = ("Alex", "Sam", "Jordan", "Taylor", "Casey", "Morgan", "Riley", "Avery")
    last_names = ("Chen", "Patel", "Garcia", "Smith", "Kim", "Jones", "Khan", "Reed")
    for region_id in range(1, 5):
        for cohort, count in (("baseline", 40), ("at_risk", 10), ("retention_control", 10)):
            ids = []
            for _ in range(count):
                customer_id = len(rows) + 1
                ids.append(customer_id)
                signup = datetime(2025, 5, 1, tzinfo=UTC)
                if cohort == "baseline":
                    signup = datetime(2024, 10, 1, tzinfo=UTC) + timedelta(days=rng.randrange(90))
                rows.append(
                    {
                        "id": customer_id,
                        "region_id": region_id,
                        "name": f"{rng.choice(first_names)} {rng.choice(last_names)}",
                        "email": None
                        if customer_id % 17 == 0
                        else f"customer{customer_id}@example.test",
                        "signed_up_at": signup.isoformat(timespec="seconds"),
                        "cohort": cohort,
                        "acquisition_channel": rng.choice(
                            ("organic", "paid_search", "referral", None)
                        ),
                        "marketing_opt_in": rng.choice((True, False, None)),
                    }
                )
            groups[region_id, cohort] = ids
    return rows, groups


def _budgets(total: int, count: int, rng: random.Random) -> list[int]:
    weights = [rng.randint(80, 120) for _ in range(count)]
    weight_total = sum(weights)
    amounts = [total * weight // weight_total for weight in weights]
    for index in range(total - sum(amounts)):
        amounts[index] += 1
    return amounts


def _cart(target: int, rng: random.Random, *, pricing_error: bool) -> list[Row]:
    # Only the eight planted lines have a unit price different from catalogue.
    lines = []
    remaining = target
    if pricing_error:
        lines.append({"product_id": 12, "quantity": 1, "unit_price_cents": 1290})
        remaining -= 1290
    while remaining >= CATALOGUE[0][3]:
        affordable = [
            (index + 1, product[3])
            for index, product in enumerate(CATALOGUE)
            if product[3] <= remaining
        ]
        product_id, price = rng.choice(affordable)
        quantity = rng.randint(1, min(3, remaining // price))
        lines.append({"product_id": product_id, "quantity": quantity, "unit_price_cents": price})
        remaining -= quantity * price
    if remaining:
        price = CATALOGUE[0][3]
        lines.append(
            {
                "product_id": 1,
                "quantity": 1,
                "unit_price_cents": price,
                "discount_cents": price - remaining,
            }
        )
    for line in lines:
        line.setdefault("discount_cents", None if rng.random() < 0.4 else 0)
        line["line_total_cents"] = line["quantity"] * line["unit_price_cents"] - (
            line["discount_cents"] or 0
        )
    return lines


def _append_order(
    tables: dict[str, list[Row]],
    rng: random.Random,
    *,
    customer_id: int,
    region_id: int,
    month: int,
    ordinal: int,
    target: int,
    status: str,
    pricing_error: bool = False,
) -> None:
    last_day = calendar.monthrange(2025, month)[1]
    if ordinal == 0:
        when = datetime(2025, month, 1, tzinfo=UTC)
    elif ordinal == ORDERS_PER_REGION_MONTH - 1:
        when = datetime(2025, month, last_day, 23, 59, 59, tzinfo=UTC)
    else:
        when = datetime(
            2025,
            month,
            rng.randint(1, last_day),
            rng.randrange(24),
            rng.randrange(60),
            rng.randrange(60),
            tzinfo=UTC,
        )
    lines = _cart(target, rng, pricing_error=pricing_error)
    order_id = len(tables["orders"]) + 1
    discount = sum(line["discount_cents"] or 0 for line in lines)
    tables["orders"].append(
        {
            "id": order_id,
            "customer_id": customer_id,
            "region_id": region_id,
            "ordered_at": when.isoformat(timespec="seconds"),
            "status": status,
            "currency": "USD",
            "subtotal_cents": target + discount,
            "discount_cents": discount,
            "total_cents": target,
        }
    )
    for line in lines:
        tables["order_items"].append(
            {"id": len(tables["order_items"]) + 1, "order_id": order_id} | line
        )


def generate(seed: int = DEFAULT_SEED) -> SyntheticDataset:
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    rng = random.Random(seed)
    customers, groups = _customers(rng)
    tables = {
        "regions": [
            {"id": index + 1, "name": name, "timezone": timezone}
            for index, (name, timezone) in enumerate(REGIONS)
        ],
        "customers": customers,
        "products": [
            {
                "id": index + 1,
                "sku": sku,
                "name": name,
                "category": category,
                "list_price_cents": price,
            }
            for index, (sku, name, category, price) in enumerate(CATALOGUE)
        ],
        "orders": [],
        "order_items": [],
        "refunds": [],
    }
    for month in range(1, 7):
        for region_id in range(1, 5):
            baseline = groups[region_id, "baseline"]
            active = baseline[:]
            if month == 5:
                active += groups[region_id, "at_risk"] + groups[region_id, "retention_control"]
            elif month == 6:
                # May -> June inactivity: at-risk 30/40, control 4/40.
                retained_risk = 3 if region_id in (1, 2) else 2
                active += groups[region_id, "at_risk"][:retained_risk]
                active += groups[region_id, "retention_control"][:9]
            buyers = active + rng.choices(active, k=ORDERS_PER_REGION_MONTH - len(active))
            rng.shuffle(buyers)
            budgets = _budgets(
                MONTHLY_REGION_REVENUE_CENTS[month - 1][region_id - 1], ORDERS_PER_REGION_MONTH, rng
            )
            for ordinal, (buyer, target) in enumerate(zip(buyers, budgets, strict=True)):
                _append_order(
                    tables,
                    rng,
                    customer_id=buyer,
                    region_id=region_id,
                    month=month,
                    ordinal=ordinal,
                    target=target,
                    status="completed",
                    pricing_error=month == 6 and region_id == 4 and ordinal < 8,
                )
            # Non-revenue orders make missing status filters measurably wrong.
            for status in ("pending", "cancelled"):
                _append_order(
                    tables,
                    rng,
                    customer_id=rng.choice(baseline),
                    region_id=region_id,
                    month=month,
                    ordinal=-1,
                    target=rng.randint(10000, 30000),
                    status=status,
                )

    first_items = {}
    for item in tables["order_items"]:
        first_items.setdefault(item["order_id"], item)
    completed = [order for order in tables["orders"] if order["status"] == "completed"]
    for ordinal, order in enumerate(completed, start=1):
        if ordinal % 11:
            continue
        item = first_items[order["id"]]
        # Some items receive two partial refunds, exposing another one-to-many join.
        for _ in range(2 if ordinal % 22 == 0 else 1):
            when = datetime.fromisoformat(order["ordered_at"]) + timedelta(days=rng.randint(1, 10))
            tables["refunds"].append(
                {
                    "id": len(tables["refunds"]) + 1,
                    "order_id": order["id"],
                    "order_item_id": item["id"],
                    "refunded_at": when.isoformat(timespec="seconds"),
                    "amount_cents": max(1, item["line_total_cents"] // 4),
                    "reason": rng.choice(("damaged", "changed_mind", "delivery_issue", None)),
                }
            )
    return SyntheticDataset(seed=seed, tables=tables)


def _literal(value: SqlValue) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    return "'" + value.replace("'", "''") + "'"


def data_sql(dataset: SyntheticDataset) -> str:
    """DDL and inserts for a caller-owned transaction and selected schema."""
    parts = [schema_sql()]
    for table, rows in dataset.tables.items():
        if not rows:
            continue
        columns = tuple(rows[0])
        for start in range(0, len(rows), 250):
            values = [
                "(" + ", ".join(_literal(row[column]) for column in columns) + ")"
                for row in rows[start : start + 250]
            ]
            parts.append(
                f"INSERT INTO {table} ({', '.join(columns)}) VALUES\n" + ",\n".join(values) + ";"
            )
    return "\n\n".join(parts) + "\n"


def render_sql(
    dataset: SyntheticDataset, *, dialect: Literal["postgres", "sqlite"] = "postgres"
) -> str:
    if dialect not in ("postgres", "sqlite"):
        raise ValueError("Unsupported SQL dialect")
    parts = [f"-- Verity synthetic dataset v1; seed={dataset.seed}; January-June 2025 UTC."]
    if dialect == "postgres":
        parts += [
            "BEGIN;",
            f"CREATE SCHEMA {SCHEMA_NAME};",
            f"SET LOCAL search_path TO {SCHEMA_NAME}, pg_catalog;",
        ]
    else:
        parts += ["PRAGMA foreign_keys = ON;", "BEGIN;"]
    parts += [data_sql(dataset).rstrip("\n"), "COMMIT;"]
    return "\n\n".join(parts) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export deterministic synthetic e-commerce SQL")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--output", type=Path, default=Path("data/generated/synthetic.sql"))
    parser.add_argument("--dialect", choices=("postgres", "sqlite"), default="postgres")
    args = parser.parse_args(argv)
    dataset = generate(args.seed)
    sql = render_sql(dataset, dialect=args.dialect)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    try:
        with args.output.open("x", encoding="utf-8", newline="\n") as handle:
            handle.write(sql)
    except FileExistsError:
        parser.exit(2, f"Output exists: {args.output}. Choose a new --output path.\n")
    print(
        json.dumps(
            {
                "seed": dataset.seed,
                "dialect": args.dialect,
                "output": str(args.output.resolve()),
                "rows": dataset.counts(),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
