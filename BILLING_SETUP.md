# Individual subscriptions and Stripe setup

Smady stores Stripe customers and subscriptions by `public.users.id`. Each login has its own plan, 30-day trial eligibility, usage allowances, and Stripe billing portal. Company/workspace membership does not grant billing access to another user.

## Configure Stripe

1. In Stripe, create USD recurring Prices matching the public plans: **$19.90 per user monthly** (`interval=month`, `interval_count=1`), **$99.90 per user every six months** (`interval=month`, `interval_count=6`), and **$149.99 per user every twelve months** (`interval=year`, `interval_count=1`). Set the corresponding `STRIPE_PRICE_*` variables to these Price IDs so Checkout matches the amounts displayed in Smady.
2. Add these values to the backend secret manager:
   - `STRIPE_SECRET_KEY`
   - `STRIPE_WEBHOOK_SECRET`
   - `STRIPE_PRICE_MONTHLY`
   - `STRIPE_PRICE_SIX_MONTH`
   - `STRIPE_PRICE_YEARLY`
   - `PUBLIC_FRONTEND_URL`
   - `ALLOWED_FRONTEND_ORIGINS`
   - `BILLING_USAGE_LIMITS_JSON` (approved positive integer `leads` and `emails` limits for every plan)
3. Configure a Stripe webhook at `https://<backend-domain>/api/billing/webhook` for `checkout.session.completed`, `customer.subscription.created`, `customer.subscription.updated`, `customer.subscription.deleted`, `invoice.payment_failed`, and `invoice.payment_succeeded`.
4. Enable Stripe's customer billing portal and allow the required payment-method and subscription-cancellation actions.
5. Choose an approved failed-payment grace period using `STRIPE_PAYMENT_GRACE_DAYS` (0–30; default 0).
6. Set `BILLING_ENFORCEMENT_ENABLED=true` only when existing customers are ready to subscribe. Before this setting is enabled, subscription records can be created and updated while current product access remains unchanged.

The backend creates the per-user `stripe_customers`, `stripe_subscriptions`, and `stripe_webhook_events` tables in the configured application schema at startup. Stripe Price amounts, currency, and recurrence are checked against the displayed prices before Checkout. Eligible accounts receive one 30-day trial; later subscriptions on the same user do not receive another trial. Subscription activation comes only from verified Stripe subscription data.

## Usage limits

Set `BILLING_USAGE_LIMITS_JSON` only after product approves the quotas. Its exact shape is:

```json
{
  "monthly": {"leads": <positive_integer>, "emails": <positive_integer>},
  "six-month": {"leads": <positive_integer>, "emails": <positive_integer>},
  "yearly": {"leads": <positive_integer>, "emails": <positive_integer>}
}
```

Replace each placeholder with a product-approved positive whole number; placeholders above are documentation and are not valid JSON values. Configure this environment variable in the backend secret manager/runtime environment (not the frontend). Do not omit a plan, use zero/negative/fractional values, or set a very large value to simulate an unlimited plan. This implementation requires finite positive caps and fails closed if configuration is missing or malformed. Quotas are measured over each Stripe subscription period. Lead generation, lead uploads, and campaign creation enforce these caps on the backend; lead runs reserve their requested count and callbacks cannot store more than the reservation. Account-row locking serializes concurrent quota checks.

### Legacy workspace subscription reconciliation

Before enabling `BILLING_ENFORCEMENT_ENABLED=true`:

1. Take a database backup and export the legacy `customer_subscriptions` rows, including status, customer ID, Stripe subscription ID, plan, and period end. Keep the export access-controlled.
2. For each nonterminal legacy row, verify its Stripe customer/subscription directly in the Stripe Dashboard. Identify the individual account holder from the business's billing records; do not infer ownership solely from workspace membership or copy the row to every member.
3. Contact the billing owner through the established support process to confirm which individual account should retain the paid subscription. Resolve ambiguous ownership before migration.
4. For each confirmed owner, create/associate one `stripe_customers` record and one `stripe_subscriptions` record for that user's UUID, using verified Stripe IDs, price/plan, status, current period dates, and product-approved usage limits. Check the Stripe customer is not already associated with a different Smady user.
5. Reconcile cancellations, expired subscriptions, pending payment failures, and duplicate Stripe subscriptions explicitly. Do not manufacture active entitlement from an unverified or shared legacy row.
6. Compare per-user database records against Stripe and the support-confirmed owner list, test read-only billing status for those accounts, and retain an audit record of the mapping.
7. Configure approved finite usage quotas for all three plans, then enable enforcement. If ownership or quota data is incomplete, leave enforcement disabled and do not enable paid checkout for affected customers.
