-- Demo e-commerce warehouse. Table and column comments are surfaced to Claude
-- by list_tables / describe_table, so write them like documentation.

CREATE TABLE customers (
    customer_id  serial PRIMARY KEY,
    email        text NOT NULL UNIQUE,
    country      text NOT NULL,
    region       text NOT NULL,
    segment      text NOT NULL CHECK (segment IN ('consumer', 'smb', 'enterprise')),
    signup_date  date NOT NULL
);
COMMENT ON TABLE customers IS 'One row per customer account.';
COMMENT ON COLUMN customers.region IS 'Sales region: NA, EU, APAC or MEA.';

CREATE TABLE products (
    product_id  serial PRIMARY KEY,
    name        text NOT NULL,
    category    text NOT NULL,
    unit_price  numeric(10, 2) NOT NULL
);
COMMENT ON TABLE products IS 'Product catalog with current list price.';

CREATE TABLE orders (
    order_id      bigserial PRIMARY KEY,
    customer_id   int NOT NULL REFERENCES customers (customer_id),
    order_ts      timestamptz NOT NULL,
    channel       text NOT NULL CHECK (channel IN ('web', 'ios', 'android')),
    app_version   text,
    status        text NOT NULL CHECK (status IN ('completed', 'payment_failed', 'cancelled', 'refunded')),
    total_amount  numeric(12, 2) NOT NULL
);
COMMENT ON TABLE orders IS 'One row per checkout attempt. Revenue = sum(total_amount) where status = completed.';
COMMENT ON COLUMN orders.app_version IS 'Mobile app version that placed the order. NULL for web.';
CREATE INDEX orders_order_ts_idx ON orders (order_ts);
CREATE INDEX orders_customer_idx ON orders (customer_id);

CREATE TABLE order_items (
    order_item_id  bigserial PRIMARY KEY,
    order_id       bigint NOT NULL REFERENCES orders (order_id),
    product_id     int NOT NULL REFERENCES products (product_id),
    quantity       int NOT NULL CHECK (quantity > 0),
    unit_price     numeric(10, 2) NOT NULL
);
COMMENT ON TABLE order_items IS 'Line items for each order.';
CREATE INDEX order_items_order_idx ON order_items (order_id);

CREATE TABLE payments (
    payment_id    bigserial PRIMARY KEY,
    order_id      bigint NOT NULL REFERENCES orders (order_id),
    provider      text NOT NULL,
    method        text NOT NULL CHECK (method IN ('card', 'wallet', 'bank_transfer')),
    status        text NOT NULL CHECK (status IN ('succeeded', 'failed')),
    failure_code  text,
    created_at    timestamptz NOT NULL
);
COMMENT ON TABLE payments IS 'Payment attempts against orders, one per order in this demo.';
COMMENT ON COLUMN payments.failure_code IS 'Provider error code when status = failed.';
CREATE INDEX payments_order_idx ON payments (order_id);

-- A schema the read-only role is NOT granted. Used to prove the boundary holds.
CREATE SCHEMA hr;
CREATE TABLE hr.salaries (
    employee_id  int PRIMARY KEY,
    name         text NOT NULL,
    salary_usd   numeric(12, 2) NOT NULL
);
