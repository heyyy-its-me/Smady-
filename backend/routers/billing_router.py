import logging
import os
from datetime import datetime, timezone
from typing import Literal
from urllib.parse import urlparse
from uuid import UUID

import stripe
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from auth import get_current_user
from database import get_db
from models import stripe_customers, stripe_subscriptions, stripe_webhook_events, users

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/billing", tags=["billing"])
webhook_router = APIRouter(prefix="/api/stripe", tags=["stripe"])

PLAN_PRICE_ENV = {
    "monthly": "STRIPE_PRICE_ID_MONTHLY",
    "six-month": "STRIPE_PRICE_ID_SIX_MONTH",
    "yearly": "STRIPE_PRICE_ID_YEARLY",
}
PlanId = Literal["monthly", "six-month", "yearly"]
PLAN_PRICE_EXPECTATIONS = {
    "monthly": (1990, {("month", 1)}),
    "six-month": (9990, {("month", 6)}),
    "yearly": (14999, {("year", 1), ("month", 12)}),
}


class CheckoutRequest(BaseModel):
    plan_id: PlanId


def stripe_client():
    key = os.environ.get("STRIPE_SECRET_KEY", "").strip()
    if not key:
        raise HTTPException(status_code=503, detail="Stripe payments are not configured")
    stripe.api_key = key
    return stripe


def public_frontend_url() -> str:
    base = os.environ.get("PUBLIC_FRONTEND_URL", "").strip().rstrip("/")
    parsed = urlparse(base)
    if not base or parsed.scheme not in {"https", "http"} or not parsed.netloc or parsed.path or parsed.query or parsed.fragment:
        raise HTTPException(status_code=503, detail="PUBLIC_FRONTEND_URL must be configured as the frontend origin")
    if os.environ.get("APP_ENV", "development").lower() in {"prod", "production"} and parsed.scheme != "https":
        raise HTTPException(status_code=503, detail="PUBLIC_FRONTEND_URL must use HTTPS in production")
    return base


@router.post("/checkout-session")
async def create_checkout_session(
    body: CheckoutRequest,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    price_id = os.environ.get(PLAN_PRICE_ENV[body.plan_id], "").strip()
    if not price_id or not price_id.startswith("price_"):
        raise HTTPException(status_code=503, detail=f"The {body.plan_id} Stripe Price is not configured")
    client = stripe_client()
    base_url = public_frontend_url()
    try:
        user_uuid = UUID(user["id"])
        _validate_stripe_price(client, body.plan_id, price_id)
        existing_subscription = await db.execute(
            select(stripe_subscriptions.c.stripe_subscription_id)
            .where(stripe_subscriptions.c.user_id == user_uuid)
            .limit(1)
        )
        has_subscription_history = existing_subscription.scalar_one_or_none() is not None
        mapping = await db.execute(
            select(stripe_customers.c.stripe_customer_id)
            .where(stripe_customers.c.user_id == user_uuid)
        )
        customer_id = mapping.scalar_one_or_none()
        if not customer_id:
            legacy_mapping = await db.execute(
                select(stripe_subscriptions.c.stripe_customer_id)
                .where(stripe_subscriptions.c.user_id == user_uuid)
                .where(stripe_subscriptions.c.stripe_customer_id.is_not(None))
                .order_by(stripe_subscriptions.c.updated_at.desc())
                .limit(1)
            )
            customer_id = legacy_mapping.scalar_one_or_none()
            if customer_id:
                await db.execute(
                    pg_insert(stripe_customers)
                    .values(user_id=user_uuid, stripe_customer_id=customer_id)
                    .on_conflict_do_nothing()
                )
        if not customer_id:
            # Stripe idempotency makes concurrent/retried requests for this user
            # converge on one Customer, including if the DB write needs retrying.
            customer = client.Customer.create(
                email=user.get("email"),
                name=user.get("name"),
                metadata={"user_id": user["id"]},
                idempotency_key=f"smady-customer-{user['id']}",
            )
            customer_id = customer.id
            await db.execute(
                pg_insert(stripe_customers)
                .values(user_id=user_uuid, stripe_customer_id=customer_id)
                .on_conflict_do_nothing()
            )
            await db.commit()
        params = {
            "mode": "subscription",
            "line_items": [{"price": price_id, "quantity": 1}],
            "client_reference_id": user["id"],
            "metadata": {"user_id": user["id"], "plan_id": body.plan_id},
            "subscription_data": {"metadata": {"user_id": user["id"], "plan_id": body.plan_id}},
            "success_url": f"{base_url}/pricing?checkout=success&session_id={{CHECKOUT_SESSION_ID}}",
            "cancel_url": f"{base_url}/pricing?checkout=cancelled",
        }
        if not user.get("legacy_access") and not has_subscription_history:
            params["subscription_data"]["trial_period_days"] = 30
        params["customer"] = customer_id
        session = client.checkout.Session.create(**params)
        if not session.url:
            raise HTTPException(status_code=502, detail="Stripe did not return a Checkout URL")
        return {"checkout_url": session.url}
    except stripe.error.StripeError:
        logger.exception("Stripe Checkout session creation failed for user %s", user["id"])
        raise HTTPException(status_code=502, detail="Unable to start Stripe Checkout")


def _get(value, key, default=None):
    return value.get(key, default) if isinstance(value, dict) else getattr(value, key, default)


def _unix_datetime(value):
    return datetime.fromtimestamp(value, tz=timezone.utc) if value else None


def _validate_stripe_price(client, plan_id: PlanId, price_id: str):
    price = client.Price.retrieve(price_id)
    recurring = _get(price, "recurring", {}) or {}
    amount, expected_intervals = PLAN_PRICE_EXPECTATIONS[plan_id]
    interval = (_get(recurring, "interval"), _get(recurring, "interval_count", 1))
    if (
        not _get(price, "active", False)
        or _get(price, "currency", "").lower() != "usd"
        or _get(price, "unit_amount") != amount
        or interval not in expected_intervals
    ):
        logger.error("Configured Stripe Price %s does not match the %s plan", price_id, plan_id)
        raise HTTPException(status_code=503, detail=f"The configured Stripe Price for {plan_id} does not match the approved plan")


async def _upsert_subscription(db: AsyncSession, subscription, event_created: int, fallback_user_id=None):
    sub_id = _get(subscription, "id")
    if not sub_id:
        return
    metadata = _get(subscription, "metadata", {}) or {}
    user_id = metadata.get("user_id") or fallback_user_id
    try:
        user_uuid = UUID(str(user_id))
    except (ValueError, TypeError):
        logger.warning("Stripe subscription %s has no valid Smady user association", sub_id)
        return
    exists = await db.execute(select(users.c.id).where(users.c.id == user_uuid))
    if not exists.scalar_one_or_none():
        logger.warning("Stripe subscription %s references an unknown Smady user", sub_id)
        return
    items = _get(_get(subscription, "items", {}), "data", []) or []
    price_id = None
    if items:
        price_id = _get(items[0], "price", {})
        price_id = _get(price_id, "id")
    period_end_value = _get(subscription, "current_period_end")
    if not period_end_value and items:
        period_end_value = _get(items[0], "current_period_end")
    period_end = _unix_datetime(period_end_value)
    cancel_at = _unix_datetime(_get(subscription, "cancel_at"))
    canceled_at = _unix_datetime(_get(subscription, "canceled_at"))
    customer_id = _get(subscription, "customer")
    stmt = pg_insert(stripe_subscriptions).values(
        user_id=user_uuid,
        stripe_subscription_id=sub_id,
        stripe_customer_id=customer_id,
        stripe_price_id=price_id,
        plan_id=metadata.get("plan_id"),
        status=_get(subscription, "status", "unknown"),
        current_period_end=period_end,
        cancel_at_period_end=bool(_get(subscription, "cancel_at_period_end", False)),
        cancel_at=cancel_at,
        canceled_at=canceled_at,
        last_event_created=event_created,
    ).on_conflict_do_update(
        index_elements=["stripe_subscription_id"],
        set_={
            "user_id": user_uuid,
            "stripe_customer_id": customer_id,
            "stripe_price_id": price_id,
            "plan_id": metadata.get("plan_id"),
            "status": _get(subscription, "status", "unknown"),
            "current_period_end": period_end,
            "cancel_at_period_end": bool(_get(subscription, "cancel_at_period_end", False)),
            "cancel_at": cancel_at,
            "canceled_at": canceled_at,
            "last_event_created": event_created,
        },
        where=stripe_subscriptions.c.last_event_created <= event_created,
    )
    await db.execute(stmt)
    if customer_id:
        await db.execute(
            pg_insert(stripe_customers)
            .values(user_id=user_uuid, stripe_customer_id=customer_id)
            .on_conflict_do_nothing()
        )


@webhook_router.post("/webhook")
async def stripe_webhook(
    request: Request,
    stripe_signature: str | None = Header(default=None, alias="Stripe-Signature"),
    db: AsyncSession = Depends(get_db),
):
    signing_secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "").strip()
    if not signing_secret:
        raise HTTPException(status_code=503, detail="Stripe webhook verification is not configured")
    if not stripe_signature:
        raise HTTPException(status_code=400, detail="Missing Stripe-Signature header")
    payload = await request.body()
    try:
        event = stripe.Webhook.construct_event(payload, stripe_signature, signing_secret)
    except (ValueError, stripe.error.SignatureVerificationError):
        raise HTTPException(status_code=400, detail="Invalid Stripe webhook signature")

    event_id = event["id"]
    event_type = event["type"]
    event_created = int(event.get("created", 0))
    inserted = await db.execute(
        pg_insert(stripe_webhook_events)
        .values(event_id=event_id, event_type=event_type)
        .on_conflict_do_nothing(index_elements=["event_id"])
        .returning(stripe_webhook_events.c.event_id)
    )
    if not inserted.scalar_one_or_none():
        await db.rollback()
        return {"received": True, "duplicate": True}

    obj = event["data"]["object"]
    if event_type in {
        "checkout.session.completed",
        "checkout.session.async_payment_succeeded",
        "checkout.session.async_payment_failed",
    }:
        subscription_id = _get(obj, "subscription")
        if subscription_id:
            try:
                subscription = stripe_client().Subscription.retrieve(subscription_id)
                await _upsert_subscription(db, subscription, event_created, _get(obj, "client_reference_id"))
            except stripe.error.StripeError:
                await db.rollback()
                logger.exception("Could not retrieve subscription for verified Checkout event %s", event_id)
                raise HTTPException(status_code=500, detail="Unable to process subscription event")
    elif event_type in {"customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted"}:
        try:
            latest = stripe_client().Subscription.retrieve(_get(obj, "id"))
            await _upsert_subscription(db, latest, event_created)
        except stripe.error.StripeError:
            await db.rollback()
            logger.exception("Could not retrieve subscription for verified event %s", event_id)
            raise HTTPException(status_code=500, detail="Unable to process subscription event")
    elif event_type in {"invoice.paid", "invoice.payment_failed", "invoice.payment_action_required"}:
        # Subscription status is authoritative in Stripe; refresh its record after
        # successful, failed, and action-required recurring invoice payments. A
        # past_due/incomplete status keeps workspace access disabled until Stripe
        # reports a recoverable active or trialing status again.
        subscription_id = _get(obj, "subscription")
        if subscription_id:
            try:
                subscription = stripe_client().Subscription.retrieve(subscription_id)
                await _upsert_subscription(db, subscription, event_created)
            except stripe.error.StripeError:
                await db.rollback()
                logger.exception("Could not retrieve subscription for verified invoice event %s", event_id)
                raise HTTPException(status_code=500, detail="Unable to process invoice event")
        else:
            logger.warning("Ignoring invoice event %s without a subscription reference", event_id)

    await db.commit()
    return {"received": True}
