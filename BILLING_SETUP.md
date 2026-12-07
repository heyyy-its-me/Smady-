# Company subscriptions and Stripe setup

Smady stores one subscription per `public.customers.id`, so users attached to the same company workspace share the plan state and any future usage allowances. No roles or per-user subscription records are added.

## Configure Stripe

1. In Stripe, create USD recurring Prices matching the public plans: **$19.90 per user monthly** (`interval=month`, `interval_count=1`), **$99.90 per user every six months** (`interval=month`, `interval_count=6`), and **$149.99 per user every twelve months** (`interval=year`, `interval_count=1`). Set the corresponding `STRIPE_PRICE_*` variables to these Price IDs so Checkout matches the amounts displayed in Smady.
2. Add these values to the backend secret manager:
   - `STRIPE_SECRET_KEY`
   - `STRIPE_WEBHOOK_SECRET`
   - `STRIPE_PRICE_MONTHLY`
   - `STRIPE_PRICE_SIX_MONTH`
   - `STRIPE_PRICE_YEARLY`
   - `PUBLIC_FRONTEND_URL`
3. Configure a Stripe webhook at `https://<backend-domain>/api/billing/webhook` for `checkout.session.completed`, `customer.subscription.created`, `customer.subscription.updated`, `customer.subscription.deleted`, `invoice.payment_failed`, and `invoice.payment_succeeded`.
4. Enable Stripe's customer billing portal and allow the required payment-method and subscription-cancellation actions.
5. Choose an approved failed-payment grace period using `STRIPE_PAYMENT_GRACE_DAYS` (0–30; default 0).
6. Set `BILLING_ENFORCEMENT_ENABLED=true` only when existing customers are ready to subscribe. Before this setting is enabled, subscription records can be created and updated while current product access remains unchanged.

The backend creates the `customer_subscriptions` table in the configured application schema at startup. The billing endpoints support Checkout, the Stripe customer portal, subscription webhooks, end-of-period cancellation, and payment-failure grace periods.

## Usage limits

The subscription record has a nullable `usage_limits` field for the final company-wide plan allowances. It remains unset until product limits are confirmed. Lead, ICP-run, and email quotas are not enforced until those values and their measurement windows are agreed and implemented. The current Checkout integration creates one subscription item at quantity 1; per-seat quantity management is not implemented yet.
