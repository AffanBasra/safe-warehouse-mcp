-- Deterministic demo data: ~90 days of orders with one planted incident.
--
-- The incident (for root-cause practice): from 2026-10-14 to 2026-10-17,
-- Android app version 5.2.0 sends card payments through provider 'paygate'
-- and most of them fail with failure_code '3ds_timeout'. Revenue dips.
-- Ask Claude: "Why did revenue drop in mid-October?"

SELECT setseed(0.42);

INSERT INTO products (name, category, unit_price)
SELECT 'Product ' || g,
       (ARRAY['electronics', 'home', 'apparel', 'beauty', 'sports'])[1 + (g % 5)],
       round((5 + random() * 295)::numeric, 2)
FROM generate_series(1, 60) AS g;

INSERT INTO customers (email, country, region, segment, signup_date)
SELECT 'customer' || g || '@example.com',
       c.country,
       c.region,
       (ARRAY['consumer', 'consumer', 'consumer', 'smb', 'enterprise'])[1 + floor(random() * 5)::int],
       date '2025-01-01' + floor(random() * 600)::int
FROM generate_series(1, 3000) AS g
CROSS JOIN LATERAL (
    SELECT * FROM (VALUES
        ('US', 'NA'), ('CA', 'NA'), ('DE', 'EU'), ('FR', 'EU'), ('GB', 'EU'),
        ('JP', 'APAC'), ('AU', 'APAC'), ('PK', 'MEA'), ('AE', 'MEA'), ('US', 'NA')
    ) AS v (country, region)
    OFFSET (g % 10) LIMIT 1
) AS c;

-- Orders: about 250 per day, 2026-08-20 through 2026-11-17.
CREATE TEMP TABLE _orders AS
SELECT o.*,
       CASE
           WHEN o.channel = 'android' AND o.method = 'card'
                AND o.order_ts >= timestamptz '2026-10-14' AND o.order_ts < timestamptz '2026-10-18'
                AND random() < 0.85
               THEN 'paygate_fail'
           WHEN random() < 0.03 THEN 'normal_fail'
           ELSE 'ok'
       END AS outcome
FROM (
    SELECT 1 + floor(random() * 3000)::int AS customer_id,
           timestamptz '2026-08-20' + (random() * interval '90 days') AS order_ts,
           (ARRAY['web', 'web', 'ios', 'android', 'android'])[1 + floor(random() * 5)::int] AS channel,
           (ARRAY['card', 'card', 'card', 'wallet', 'bank_transfer'])[1 + floor(random() * 5)::int] AS method
    FROM generate_series(1, 22500)
) AS o;

INSERT INTO orders (customer_id, order_ts, channel, app_version, status, total_amount)
SELECT customer_id,
       order_ts,
       channel,
       CASE
           WHEN channel = 'web' THEN NULL
           WHEN channel = 'android' AND order_ts >= timestamptz '2026-10-14' THEN '5.2.0'
           WHEN channel = 'android' THEN '5.1.3'
           ELSE '7.4.1'
       END,
       CASE
           WHEN outcome <> 'ok' THEN 'payment_failed'
           WHEN random() < 0.04 THEN 'refunded'
           WHEN random() < 0.03 THEN 'cancelled'
           ELSE 'completed'
       END,
       0
FROM _orders
ORDER BY order_ts;

-- Line items: 1 to 4 per order, then roll totals up.
INSERT INTO order_items (order_id, product_id, quantity, unit_price)
SELECT o.order_id, p.product_id, 1 + floor(random() * 3)::int, p.unit_price
FROM orders AS o
CROSS JOIN LATERAL generate_series(1, 1 + (o.order_id % 4)::int) AS n
JOIN products AS p ON p.product_id = 1 + ((o.order_id * 7 + n * 13) % 60);

UPDATE orders AS o
SET total_amount = t.total
FROM (SELECT order_id, sum(quantity * unit_price) AS total FROM order_items GROUP BY order_id) AS t
WHERE t.order_id = o.order_id;

-- Payments: match each order back to its generated method/outcome by timestamp.
INSERT INTO payments (order_id, provider, method, status, failure_code, created_at)
SELECT o.order_id,
       CASE
           WHEN s.method = 'card' AND o.channel = 'android' AND o.order_ts >= timestamptz '2026-10-14' THEN 'paygate'
           WHEN s.method = 'card' THEN 'stripe'
           WHEN s.method = 'wallet' THEN 'applepay_gpay'
           ELSE 'plaid'
       END,
       s.method,
       CASE WHEN s.outcome = 'ok' THEN 'succeeded' ELSE 'failed' END,
       CASE s.outcome
           WHEN 'paygate_fail' THEN '3ds_timeout'
           WHEN 'normal_fail' THEN (ARRAY['insufficient_funds', 'card_declined', 'expired_card'])[1 + floor(random() * 3)::int]
       END,
       o.order_ts + interval '3 seconds'
FROM orders AS o
JOIN _orders AS s ON s.order_ts = o.order_ts AND s.customer_id = o.customer_id;

INSERT INTO hr.salaries VALUES (1, 'Jane Doe', 185000), (2, 'John Roe', 142000);

ANALYZE;
