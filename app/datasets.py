"""Dataset boundaries and metric definitions; no expected answers or source rows."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Dataset:
    id: str
    schema: str
    tables: tuple[str, ...]
    description: str


DATASETS = {
    "synthetic_ecommerce": Dataset(
        "synthetic_ecommerce",
        "analytics_synthetic",
        ("regions", "customers", "products", "orders", "order_items", "refunds"),
        "E-commerce in USD integer cents. Completed-order revenue sums orders.total_cents "
        "where status='completed', after discounts and before refunds. "
        "Refunds are separate events. "
        "Order and item grain differ; pre-aggregate before joining. Nullable line discounts mean "
        "zero in arithmetic. Use explicit full UTC month windows and region at purchase time. "
        "Cohort inactivity compares distinct active customers across explicitly named months. "
        "Catalogue prices and charged unit prices are separate. Do not infer causality.",
    ),
    "uci_bank_marketing": Dataset(
        "uci_bank_marketing",
        "analytics_public",
        ("contacts",),
        "UCI Bank Marketing campaign records, not unique people. Balances are integer euros, "
        "not sales revenue. Unknown categories and not-previously-contacted pdays are NULL. "
        "raw preserves original strings. The CSV has day/month but no year; do not invent a full "
        "date or customer identifier. subscribed is a boolean. Do not infer causality.",
    ),
}


def get_dataset(dataset_id: str) -> Dataset:
    try:
        return DATASETS[dataset_id]
    except KeyError:
        raise ValueError("Unknown dataset") from None
