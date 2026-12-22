import uuid
from sqlalchemy import Table, Column, String, Integer, Text, DateTime, Date, ForeignKey, Boolean, Numeric, BigInteger, ARRAY, Index
from sqlalchemy.dialects.postgresql import UUID, JSONB
from sqlalchemy.sql import func
from database import metadata, DB_SCHEMA

# ── Real / shared tables — live in "public", already exist on the real RDS.
# Defined here for reads/writes; create_all() skips them since they exist (checkfirst).

customers = Table(
    "customers", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
    Column("name", String),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    schema="public",
)

users = Table(
    "users", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
    Column("email", String, nullable=False, unique=True),
    Column("password_hash", String, nullable=False),
    Column("full_name", Text),
    Column("customer_id", UUID(as_uuid=True), ForeignKey("public.customers.id"), nullable=True),
    Column("is_active", Boolean, server_default="true"),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    schema="public",
)

company_profiles = Table(
    "company_profiles", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
    Column("customer_id", UUID(as_uuid=True), ForeignKey("public.customers.id")),
    Column("company_name", String),
    Column("product_name", String),
    Column("positioning", Text),
    Column("differentiator", Text),
    Column("core_problem", Text),
    Column("buyer_pain", Text),
    Column("target_segment", String),
    Column("confidence_score", Numeric),
    Column("icp_data", JSONB),
    Column("gtm_strategy", JSONB),
    Column("buyer_persona", JSONB),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    schema="public",
)

lead_results = Table(
    "lead_results", metadata,
    Column("request_id", Text),
    Column("customer_id", Text),
    Column("user_id", Text),
    Column("leads", JSONB),
    Column("total_count", Integer),
    Column("status", Text),
    Column("error", Text),
    Column("created_at", BigInteger),
    Column("completed_at", BigInteger),
    Column("updated_at", DateTime(timezone=False)),
    schema="public",
)

run_status = Table(
    "run_status", metadata,
    Column("request_id", UUID(as_uuid=True)),
    Column("stage", Text),
    Column("status", Text),
    Column("updated_at", DateTime(timezone=False)),
    schema="public",
)

# ── New tables (public) added for Meetings & Proposals, per spec.

meetings = Table(
    "meetings", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
    Column("user_id", UUID(as_uuid=True), ForeignKey("public.users.id"), nullable=False),
    Column("request_id", UUID(as_uuid=True), nullable=True),
    Column("lead_name", Text),
    Column("lead_email", Text),
    Column("meeting_date", DateTime(timezone=True), nullable=False),
    Column("meeting_link", Text),
    Column("status", Text, nullable=False, server_default="Pending Reply"),
    Column("source", Text, nullable=False, server_default="manual"),
    Column("notes", Text),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    schema="public",
)

proposal_results = Table(
    "proposal_results", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
    Column("user_id", UUID(as_uuid=True), ForeignKey("public.users.id"), nullable=False),
    Column("request_id", UUID(as_uuid=True), nullable=True),
    Column("lead_name", Text),
    Column("lead_email", Text),
    Column("proposal_json", JSONB),
    Column("guardrail_errors", JSONB),
    Column("reviewer_approved", Boolean, nullable=False, server_default="false"),
    Column("final_status", Text, nullable=False, server_default="Needs Review"),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    schema="public",
)

# n8n-managed proposal review log — written by the Proposal Agent workflow.
# Uses an INTEGER serial id (not UUID). meeting_id is the Fireflies transcript ID (text).
# guardrail_errors and reviewer_issues are TEXT[] arrays in the real DB.
# Note: n8n does NOT set user_id/customer_id; ownership is inferred via lead_email.
public_proposal_review_log = Table(
    "proposal_review_log", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("meeting_id", Text),
    Column("lead_email", Text),
    Column("proposal_json", JSONB),
    Column("guardrail_errors", ARRAY(Text)),
    Column("reviewer_approved", Boolean),
    Column("reviewer_issues", ARRAY(Text)),
    Column("final_status", Text),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("context_json", JSONB),
    Column("customer_id", UUID(as_uuid=True), nullable=True),
    Column("user_id", UUID(as_uuid=True), nullable=True),
    schema="public",
    extend_existing=True,
)

# Active pricing packages — read by n8n Proposal Agent and displayed in the app.
# user_id is nullable: NULL rows are "global" fallback plans visible to everyone;
# a set user_id scopes the plan to that user only (their own custom pricing catalog).
pricing_packages = Table(
    "pricing_packages", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", UUID(as_uuid=True), ForeignKey("public.users.id"), nullable=True),
    Column("package_name", Text, nullable=False),
    Column("floor_price", Numeric, nullable=False),
    Column("ceiling_price", Numeric, nullable=False),
    Column("includes", Text),
    Column("valid_days", Integer),
    Column("active", Boolean),
    Column("updated_at", DateTime(timezone=True)),
    schema="public",
    extend_existing=True,
)

# Stripe billing records are app-owned and live in DB_SCHEMA. Stripe remains the
# source of truth for amounts and subscription state; these rows provide ownership
# and idempotency for verified webhook events.
stripe_subscriptions = Table(
    "stripe_subscriptions", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
    Column("user_id", UUID(as_uuid=True), ForeignKey("public.users.id"), nullable=False),
    Column("stripe_subscription_id", String, nullable=False, unique=True),
    Column("stripe_customer_id", String),
    Column("stripe_price_id", String),
    Column("plan_id", String),
    Column("plan_key", String),
    Column("status", String, nullable=False),
    Column("current_period_start", DateTime(timezone=True)),
    Column("current_period_end", DateTime(timezone=True)),
    Column("grace_period_ends_at", DateTime(timezone=True)),
    Column("usage_limits", JSONB),
    Column("cancel_at_period_end", Boolean, nullable=False, server_default="false"),
    Column("cancel_at", DateTime(timezone=True)),
    Column("canceled_at", DateTime(timezone=True)),
    Column("last_event_created", BigInteger, nullable=False, server_default="0"),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    schema=DB_SCHEMA,
)

stripe_customers = Table(
    "stripe_customers", metadata,
    Column("user_id", UUID(as_uuid=True), ForeignKey("public.users.id"), primary_key=True),
    Column("stripe_customer_id", String, nullable=False, unique=True),
    Column("trial_consumed", Boolean, nullable=False, server_default="false"),
    Column("trial_checkout_session_id", String),
    Column("trial_claimed_plan_key", String),
    Column("trial_claimed_until", DateTime(timezone=True)),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    schema=DB_SCHEMA,
)

stripe_webhook_events = Table(
    "stripe_webhook_events", metadata,
    Column("event_id", String, primary_key=True),
    Column("event_type", String, nullable=False),
    Column("processed_at", DateTime(timezone=True), server_default=func.now()),
    schema=DB_SCHEMA,
)

customer_subscription_webhook_events = Table(
    "customer_subscription_webhook_events", metadata,
    Column("event_id", String, primary_key=True),
    Column("event_type", String, nullable=False),
    Column("processed_at", DateTime(timezone=True), server_default=func.now()),
    schema=DB_SCHEMA,
)

# ── App-internal tables (own schema, e.g. "smady") — brand new / created by us.
# Kept isolated from the real "public" schema table names (leads, meetings, proposals, etc.)
# to avoid any collision with the live n8n-managed data.

login_attempts = Table(
    "login_attempts", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("identifier", String, nullable=False, unique=True),
    Column("attempts", Integer, server_default="0"),
    Column("locked_until", DateTime(timezone=True), nullable=True),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    schema=DB_SCHEMA,
)

google_accounts = Table(
    "google_accounts", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
    Column("user_id", UUID(as_uuid=True), ForeignKey("public.users.id"), nullable=False, unique=True),
    Column("google_sub", String, nullable=False, unique=True),
    Column("email", String, nullable=False),
    Column("access_token_encrypted", Text, nullable=True),
    Column("refresh_token_encrypted", Text, nullable=False),
    Column("token_expires_at", DateTime(timezone=True), nullable=True),
    Column("scopes", Text, nullable=False, server_default=""),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    schema=DB_SCHEMA,
)

google_identities = Table(
    "google_identities", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
    Column("user_id", UUID(as_uuid=True), ForeignKey("public.users.id"), nullable=False, unique=True),
    Column("google_sub", String, nullable=False, unique=True),
    Column("email", String, nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    schema=DB_SCHEMA,
)

customer_subscriptions = Table(
    "customer_subscriptions", metadata,
    Column("customer_id", UUID(as_uuid=True), ForeignKey("public.customers.id"), primary_key=True),
    Column("stripe_customer_id", String, unique=True, nullable=True),
    Column("stripe_subscription_id", String, unique=True, nullable=True),
    Column("stripe_price_id", String, nullable=True),
    Column("plan_key", String, nullable=True),
    Column("status", String, nullable=False, server_default="inactive"),
    Column("current_period_start", DateTime(timezone=True), nullable=True),
    Column("current_period_end", DateTime(timezone=True), nullable=True),
    Column("cancel_at_period_end", Boolean, nullable=False, server_default="false"),
    Column("grace_period_ends_at", DateTime(timezone=True), nullable=True),
    Column("last_stripe_event_created", BigInteger, nullable=False, server_default="0"),
    # Plan allowances are intentionally unset until product limits are finalized.
    Column("usage_limits", JSONB, nullable=True),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    schema=DB_SCHEMA,
)

password_reset_tokens = Table(
    "password_reset_tokens", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
    Column("user_id", UUID(as_uuid=True), ForeignKey("public.users.id"), nullable=False),
    Column("token", String, nullable=False, unique=True),
    Column("expires_at", DateTime(timezone=True), nullable=False),
    Column("used", Boolean, server_default="false"),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    schema=DB_SCHEMA,
)

icp_profiles = Table(
    "icp_profiles", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
    Column("user_id", UUID(as_uuid=True), ForeignKey("public.users.id"), nullable=False),
    Column("request_id", UUID(as_uuid=True), nullable=False, unique=True),
    Column("status", String, nullable=False, server_default="pending"),
    Column("input", JSONB),
    Column("result", JSONB, nullable=True),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    schema=DB_SCHEMA,
)

lead_runs = Table(
    "lead_runs", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
    Column("user_id", UUID(as_uuid=True), ForeignKey("public.users.id"), nullable=False),
    Column("customer_id", UUID(as_uuid=True), nullable=False),
    Column("request_id", UUID(as_uuid=True), nullable=False, unique=True),
    Column("filters", JSONB),
    Column("status", String, nullable=False, server_default="pending"),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    schema=DB_SCHEMA,
)

leads = Table(
    "leads", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
    Column("user_id", UUID(as_uuid=True), ForeignKey("public.users.id"), nullable=False),
    Column("lead_run_id", UUID(as_uuid=True), ForeignKey(f"{DB_SCHEMA}.lead_runs.id"), nullable=True),
    Column("name", String),
    Column("title", String),
    Column("company", String),
    Column("domain", String),
    Column("email", String),
    Column("linkedin", String),
    Column("status", String, server_default="New"),
    Column("source", String, server_default="Agent"),
    Column("about", Text),
    Column("assigned", JSONB, server_default="[]"),
    Column("sequence_progress", Integer, server_default="0"),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    schema=DB_SCHEMA,
)

outreach_campaigns = Table(
    "outreach_campaigns", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
    Column("user_id", UUID(as_uuid=True), ForeignKey("public.users.id"), nullable=False),
    Column("customer_id", UUID(as_uuid=True), nullable=False),
    Column("request_id", UUID(as_uuid=True), nullable=False, unique=True),
    Column("name", String),
    Column("leads_count", Integer, server_default="0"),
    Column("status", String, server_default="Queued"),
    Column("subject", Text),
    Column("body", Text),
    Column("recipients_opted_in", Boolean, nullable=False, server_default="false"),
    Column("recipients_opted_in_at", DateTime(timezone=True), nullable=True),
    Column("sent_date", Date, nullable=True),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    schema=DB_SCHEMA,
)

outreach_emails = Table(
    "outreach_emails", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
    Column("campaign_id", UUID(as_uuid=True), ForeignKey(f"{DB_SCHEMA}.outreach_campaigns.id"), nullable=True),
    Column("lead_id", Text, nullable=True),
    Column("email", String),
    Column("status", String, server_default="queued"),
    Column("sent_at", DateTime(timezone=True), nullable=True),
    Column("opened_at", DateTime(timezone=True), nullable=True),
    Column("replied_at", DateTime(timezone=True), nullable=True),
    Column("bounced_at", DateTime(timezone=True), nullable=True),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    schema=DB_SCHEMA,
)

# Durable per-campaign recipient gate. Historical protection also consults
# outreach_emails before creating the first claim for a campaign/lead pair.
outreach_send_claims = Table(
    "outreach_send_claims", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
    Column("campaign_id", UUID(as_uuid=True), ForeignKey(f"{DB_SCHEMA}.outreach_campaigns.id", ondelete="CASCADE"), nullable=False),
    Column("user_id", UUID(as_uuid=True), ForeignKey("public.users.id", ondelete="CASCADE"), nullable=False),
    Column("lead_id", Text, nullable=False),
    Column("recipient_email", String, nullable=False),
    Column("status", String, nullable=False, server_default="sending"),
    Column("attempt_count", Integer, nullable=False, server_default="1"),
    Column("gmail_message_id", Text, nullable=True),
    Column("last_error_code", String, nullable=True),
    Column("created_at", DateTime(timezone=True), server_default=func.now()),
    Column("updated_at", DateTime(timezone=True), server_default=func.now(), onupdate=func.now()),
    schema=DB_SCHEMA,
)
Index("uq_outreach_send_claim_campaign_lead", outreach_send_claims.c.campaign_id, outreach_send_claims.c.lead_id, unique=True)

# Store only a normalized recipient hash. Suppressions are scoped to the
# individual Smady account whose sender identity carried the unsubscribe link.
outreach_suppressions = Table(
    "outreach_suppressions", metadata,
    Column("id", UUID(as_uuid=True), primary_key=True, default=uuid.uuid4),
    Column("user_id", UUID(as_uuid=True), ForeignKey("public.users.id", ondelete="CASCADE"), nullable=False),
    Column("email_hash", String(64), nullable=False),
    Column("created_at", DateTime(timezone=True), server_default=func.now(), nullable=False),
    schema=DB_SCHEMA,
)
Index("uq_outreach_suppression_user_email", outreach_suppressions.c.user_id, outreach_suppressions.c.email_hash, unique=True)
