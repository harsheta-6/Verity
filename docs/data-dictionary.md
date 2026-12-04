# Phase 1 data dictionary and ground-truth key

This is the benchmark author's key. It must not be supplied to the analyst or
independent re-deriver in later phases. Their prompts should receive the schema
and business metric definitions; expected answers belong only in evaluation.

## Synthetic dataset

Dataset ID: `synthetic_ecommerce`. PostgreSQL schema: `analytics_synthetic`.
Generator version 1, default seed 42, order window
`[2025-01-01T00:00:00Z, 2025-07-01T00:00:00Z)`. All amounts are integer USD cents.
All timestamps are `TIMESTAMPTZ` and are generated with UTC offsets. Use explicit
UTC month boundaries; regional local-time months are a different question.

Primary keys are explicit `BIGINT` values assigned by the generator. They do not
encode chronology. Fields are non-null unless marked nullable below. The default
dataset contains 4 regions, 240 customers, 16 products, 1,968 orders, 13,547 items,
and 261 refunds. Item details change with seed; the planted business truths remain.

### `regions` — one row per sales region

| Column | Meaning |
| --- | --- |
| `id` | Primary key; IDs 1–4 correspond to North, South, East, West |
| `name` | Unique region name |
| `timezone` | IANA timezone for local-time analyses; does not change the UTC truth windows |

### `customers` — one row per synthetic customer

| Column | Meaning |
| --- | --- |
| `id` | Primary key |
| `region_id` | Foreign key to the customer's region |
| `name` | Fictional name; not unique |
| `email` | Unique when present; nullable, deliberately absent for some customers |
| `signed_up_at` | UTC signup timestamp; baseline customers predate 2025 |
| `cohort` | `baseline`, `at_risk`, or `retention_control`; the latter two sign up May 1 |
| `acquisition_channel` | Nullable acquisition label; missing is not a separate known channel |
| `marketing_opt_in` | Nullable boolean; null means unknown consent status |

### `products` — one row per catalogue SKU

| Column | Meaning |
| --- | --- |
| `id` | Primary key |
| `sku` | Unique stable product code |
| `name` | Product name |
| `category` | Catalogue category |
| `list_price_cents` | Positive catalogue price per unit, fixed for this dataset |

### `orders` — one row per checkout

| Column | Meaning |
| --- | --- |
| `id` | Primary key |
| `customer_id` | Foreign key to the buyer |
| `region_id` | Region snapshot at purchase; use this for regional revenue |
| `ordered_at` | UTC purchase timestamp |
| `status` | `completed`, `pending`, or `cancelled` |
| `currency` | Always `USD`; prevents mixing the public dataset's euro balances with sales |
| `subtotal_cents` | Sum of `quantity * unit_price_cents` across this order's items |
| `discount_cents` | Sum of recorded line discounts, treating null as zero |
| `total_cents` | Subtotal minus discounts; equals the sum of line totals |

There are 80 completed orders per region per month, plus one pending and one
cancelled order. Pending/cancelled rows have item values but contribute no
completed-order revenue. Taxes, shipping, and currency conversion are absent.

### `order_items` — one row per order line, not one row per unit

| Column | Meaning |
| --- | --- |
| `id` | Primary key; also part of the composite refund foreign key |
| `order_id` | Foreign key to the parent order; many items can share an order |
| `product_id` | Foreign key to the catalogue product |
| `quantity` | Positive integer units on this line |
| `unit_price_cents` | Positive charged price per unit, captured independently of catalogue price |
| `discount_cents` | Nullable line-level coupon amount, not a per-unit discount; null contributes zero |
| `line_total_cents` | `quantity * unit_price_cents - COALESCE(discount_cents, 0)` |

The same product may appear on multiple lines. Count distinct order/customer IDs
at their own grain. Summing order totals after joining to items inflates revenue.

### `refunds` — one row per partial refund event

| Column | Meaning |
| --- | --- |
| `id` | Primary key |
| `order_id` | Refunded order's foreign key |
| `order_item_id` | Refunded line; a composite foreign key enforces the same order |
| `refunded_at` | UTC event timestamp after purchase; can fall in July |
| `amount_cents` | Positive partial refund; all refunds of a line sum to no more than its value |
| `reason` | Nullable event reason |

Some lines have two refunds. Aggregate refunds to the desired grain before
joining them to order/item totals. Revenue below is before refunds. Net cashflow
by refund date and net sales attributed back to order date are different metrics.

## Planted truths

Completed-order revenue is `SUM(orders.total_cents)` with `status='completed'`.
The equivalent item calculation sums line totals after joining to completed
orders. Executable PostgreSQL checks and their independently stated expectations
are in [ground_truth.py](../bench/ground_truth.py).

### Monthly completed-order revenue, cents

| UTC month | North | South | East | West | Total |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2025-01 | 2400000 | 1800000 | 2000000 | 2000000 | 8200000 |
| 2025-02 | 2520000 | 1890000 | 2100000 | 2100000 | 8610000 |
| 2025-03 | 2640000 | 1980000 | 2200000 | 2200000 | 9020000 |
| 2025-04 | 2760000 | 2070000 | 2300000 | 2300000 | 9430000 |
| 2025-05 | 2880000 | 2160000 | 2400000 | 2400000 | 9840000 |
| 2025-06 | 3000000 | 2250000 | 2500000 | 1800000 | 9550000 |

West falls from $24,000 in May to $18,000 in June: a $6,000 or **25% drop**.
Both are full UTC months. The table describes a planted monthly pattern; six
months alone do not establish recurring annual seasonality or its cause.

### Pricing error

Exactly eight June West completed-order lines each sell one `EARBUDS` unit for
1,290 cents against a 12,900-cent catalogue price: **90% below catalogue**.
All other unit prices match their catalogue price. The eight-unit catalogue-price
gap is 92,880 cents ($928.80). This is a price gap, not a proven causal estimate
of lost revenue; the generator fixes basket revenue independently.

### Cohort inactivity proxy

The denominator is distinct customers with a completed order in May. The numerator
is those same customers with no completed order in June. This is one-month
inactivity, not proof of permanent churn or a causal explanation for the decline.

| Cohort | May active | Inactive in June | Inactivity rate |
| --- | ---: | ---: | ---: |
| `at_risk` | 40 | 30 | 75% |
| `retention_control` | 40 | 4 | 10% |
| `baseline` | 160 | 0 | 0% |

Use `DISTINCT` customer IDs in both periods. Counting order lines or all enrolled
customers as the denominator answers a different question.

## Public dataset

Dataset ID: `uci_bank_marketing`. Schema: `analytics_public`. Table: `contacts`.
The importer loads the complete **45,211-row `bank-full.csv`**, not the 10% sample
or the separate bank-additional version. One row represents a source campaign
record. There is no reliable customer identifier, so rows are not distinct people.

Attribution: Moro, S., Rita, P., & Cortez, P. (2014),
[Bank Marketing, UCI Machine Learning Repository](https://archive.ics.uci.edu/dataset/222/bank%2Bmarketing),
[DOI 10.24432/C5K306](https://doi.org/10.24432/C5K306).
Licence: [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
These imported source observations are separate from the synthetic truth key.

### Source-to-table mapping

| Source field | Database column | Handling |
| --- | --- | --- |
| CSV row position | `source_row` | Primary key; header is line 1, data positions run 2–45212 |
| age | `age` | Integer age |
| job | `job` | `unknown` becomes null |
| marital | `marital` | Category; unknown/blank becomes null |
| education | `education` | `unknown` becomes null |
| default | `credit_default` | yes/no to nullable boolean |
| balance | `balance_eur` | Integer average yearly euro balance; negative values retained |
| housing | `housing_loan` | yes/no to nullable boolean |
| loan | `personal_loan` | yes/no to nullable boolean |
| contact | `contact_method` | `unknown` becomes null |
| day | `contact_day` | Day of month; no complete date is invented |
| month | `contact_month` | Month label; the CSV has no year column |
| duration | `duration_seconds` | Non-negative duration; zero values retained |
| campaign | `campaign_contacts` | Positive contact count, including the current contact |
| pdays | `days_since_previous_contact` | `-1` means not previously contacted and becomes null |
| previous | `previous_contacts` | Prior contact count |
| poutcome | `previous_outcome` | Unknown/blank becomes null |
| y | `subscribed` | Required yes/no boolean |
| Entire source row | `raw` | Unmodified field strings in JSONB, including original missing-value markers |

Rows are never deduplicated or discarded to resolve missing values. The importer
rejects unexpected headers, invalid categories, changed checksums, and incomplete
rows. Source row positions support exact trace-back. Profile checks found 5,289
subscribed rows, 288 unknown jobs, 1,857 unknown education values, 13,020 unknown
contact methods, and 36,954 not-previously-contacted markers. Balances range from
−8,019 to 102,127 euros. Counts are recorded in the validation artifact.

`analytics_public.source_metadata` stores `dataset_id`, `source_url`, `citation`,
`license`, `archive_sha256`, `csv_sha256`, and `row_count`. Both archive and extracted
CSV checksums are pinned in `bench/public_data.py`. Dataset registration lives in
`verity.dataset_registry`, a private state table unreadable by the analytics role.
