-- Individual-user Stripe billing migration.
-- Run with psql -v ON_ERROR_STOP=1 -v DB_SCHEMA=smady (substitute the actual schema).
-- Additive only: legacy company-level customer_subscriptions and existing
-- stripe_subscriptions rows are retained. Do not copy a company subscription
-- to every user. Reconcile a legacy record only where stripe_customers maps its
-- exact Stripe customer to the actual paying user.
-- Reconciliation report: company-level rows with zero or multiple member
-- users, and any exact Stripe customer-to-user mappings, are shown for review.
SELECT cs.customer_id, cs.stripe_customer_id, cs.stripe_subscription_id,
       cs.status, sc.user_id AS mapped_user_id, u.email AS mapped_user_email,
       count(members.id) AS company_member_count
FROM :"DB_SCHEMA".customer_subscriptions AS cs
LEFT JOIN :"DB_SCHEMA".stripe_customers AS sc
       ON sc.stripe_customer_id = cs.stripe_customer_id
LEFT JOIN public.users AS u ON u.id = sc.user_id
LEFT JOIN public.users AS members ON members.customer_id = cs.customer_id
WHERE cs.stripe_subscription_id IS NOT NULL
GROUP BY cs.customer_id, cs.stripe_customer_id, cs.stripe_subscription_id,
         cs.status, sc.user_id, u.email
ORDER BY cs.customer_id;

-- Preflight: inspect these rows before applying the unique live-subscription
-- index below. Resolve duplicate active subscriptions for one user explicitly.
SELECT user_id, array_agg(stripe_subscription_id ORDER BY stripe_subscription_id) AS subscription_ids
FROM :"DB_SCHEMA".stripe_subscriptions
WHERE status IN ('incomplete', 'trialing', 'active', 'past_due', 'unpaid', 'paused')
GROUP BY user_id
HAVING count(*) > 1;

BEGIN;

ALTER TABLE :"DB_SCHEMA".stripe_subscriptions
    ADD COLUMN IF NOT EXISTS trial_start TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS trial_end TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS current_period_start TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS subscription_start TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS ended_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS grace_period_ends_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS billing_interval VARCHAR,
    ADD COLUMN IF NOT EXISTS billing_interval_count INTEGER;

UPDATE :"DB_SCHEMA".stripe_subscriptions
SET billing_interval = CASE plan_id
        WHEN 'monthly' THEN 'month'
        WHEN 'six-month' THEN 'month'
        WHEN 'yearly' THEN 'year'
        ELSE billing_interval
    END,
    billing_interval_count = CASE plan_id
        WHEN 'monthly' THEN 1
        WHEN 'six-month' THEN 6
        WHEN 'yearly' THEN 1
        ELSE billing_interval_count
    END
WHERE billing_interval IS NULL OR billing_interval_count IS NULL;

ALTER TABLE :"DB_SCHEMA".stripe_webhook_events
    ADD COLUMN IF NOT EXISTS stripe_created BIGINT;

ALTER TABLE :"DB_SCHEMA".outreach_emails
    ADD COLUMN IF NOT EXISTS source_event_key VARCHAR;

CREATE TABLE IF NOT EXISTS :"DB_SCHEMA".stripe_checkout_sessions (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES public.users(id),
    plan_id VARCHAR NOT NULL,
    idempotency_key VARCHAR NOT NULL UNIQUE,
    stripe_session_id VARCHAR UNIQUE,
    stripe_session_url TEXT,
    status VARCHAR NOT NULL DEFAULT 'creating',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_stripe_checkout_one_open_per_user
    ON :"DB_SCHEMA".stripe_checkout_sessions(user_id)
    WHERE status IN ('creating', 'open');

CREATE TABLE IF NOT EXISTS :"DB_SCHEMA".usage_events (
    id UUID PRIMARY KEY,
    user_id UUID NOT NULL REFERENCES public.users(id),
    customer_id UUID REFERENCES public.customers(id),
    activity_type VARCHAR NOT NULL,
    quantity INTEGER NOT NULL CHECK (quantity >= 0),
    source_key VARCHAR NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    details JSONB,
    CONSTRAINT uq_usage_events_activity_source UNIQUE(activity_type, source_key)
);

CREATE INDEX IF NOT EXISTS ix_usage_events_user_occurred
    ON :"DB_SCHEMA".usage_events(user_id, occurred_at);

CREATE UNIQUE INDEX IF NOT EXISTS uq_outreach_emails_source_event_key
    ON :"DB_SCHEMA".outreach_emails(source_event_key)
    WHERE source_event_key IS NOT NULL;

CREATE UNIQUE INDEX IF NOT EXISTS uq_stripe_subscriptions_one_live_per_user
    ON :"DB_SCHEMA".stripe_subscriptions(user_id)
    WHERE status IN ('incomplete', 'trialing', 'active', 'past_due', 'unpaid', 'paused');

COMMIT;
