-- Table definitions shared by the PostgreSQL seed and local SQLite checks.
-- The PostgreSQL export creates and selects analytics_synthetic before these run.
-- Monetary amounts are USD integer cents; all timestamps are generated in UTC.

CREATE TABLE regions (
    id BIGINT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    timezone TEXT NOT NULL
);

CREATE TABLE customers (
    id BIGINT PRIMARY KEY,
    region_id BIGINT NOT NULL REFERENCES regions(id),
    name TEXT NOT NULL,
    email TEXT UNIQUE,
    signed_up_at TIMESTAMPTZ NOT NULL,
    cohort TEXT NOT NULL CHECK (cohort IN ('baseline', 'at_risk', 'retention_control')),
    acquisition_channel TEXT,
    marketing_opt_in BOOLEAN
);

CREATE TABLE products (
    id BIGINT PRIMARY KEY,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    list_price_cents BIGINT NOT NULL CHECK (list_price_cents > 0)
);

CREATE TABLE orders (
    id BIGINT PRIMARY KEY,
    customer_id BIGINT NOT NULL REFERENCES customers(id),
    region_id BIGINT NOT NULL REFERENCES regions(id),
    ordered_at TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('completed', 'pending', 'cancelled')),
    currency TEXT NOT NULL CHECK (currency = 'USD'),
    subtotal_cents BIGINT NOT NULL CHECK (subtotal_cents > 0),
    discount_cents BIGINT NOT NULL CHECK (discount_cents >= 0),
    total_cents BIGINT NOT NULL CHECK (total_cents > 0),
    CHECK (total_cents = subtotal_cents - discount_cents)
);

CREATE TABLE order_items (
    id BIGINT PRIMARY KEY,
    order_id BIGINT NOT NULL REFERENCES orders(id),
    product_id BIGINT NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_cents BIGINT NOT NULL CHECK (unit_price_cents > 0),
    -- NULL means no recorded coupon, and contributes zero to line arithmetic.
    discount_cents BIGINT CHECK (discount_cents >= 0),
    line_total_cents BIGINT NOT NULL CHECK (line_total_cents > 0),
    UNIQUE (id, order_id),
    CHECK (line_total_cents = quantity * unit_price_cents - COALESCE(discount_cents, 0))
);

CREATE TABLE refunds (
    id BIGINT PRIMARY KEY,
    order_id BIGINT NOT NULL REFERENCES orders(id),
    order_item_id BIGINT NOT NULL,
    refunded_at TIMESTAMPTZ NOT NULL,
    amount_cents BIGINT NOT NULL CHECK (amount_cents > 0),
    reason TEXT,
    -- A refund's item must belong to the same order, not just any valid item.
    FOREIGN KEY (order_item_id, order_id) REFERENCES order_items(id, order_id)
);

CREATE INDEX customers_region_idx ON customers(region_id);
CREATE INDEX orders_customer_date_idx ON orders(customer_id, ordered_at);
CREATE INDEX orders_region_date_idx ON orders(region_id, ordered_at);
CREATE INDEX orders_status_date_idx ON orders(status, ordered_at);
CREATE INDEX order_items_order_idx ON order_items(order_id);
CREATE INDEX order_items_product_idx ON order_items(product_id);
CREATE INDEX refunds_order_idx ON refunds(order_id);
CREATE INDEX refunds_item_idx ON refunds(order_item_id);
