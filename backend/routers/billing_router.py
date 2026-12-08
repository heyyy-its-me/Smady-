"""Per-user Stripe subscriptions, checkout, portal and webhook synchronization."""
import asyncio
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.parse import urlparse

import stripe
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import or_, select, update, func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from auth import get_current_user, subscription_access_enabled, _subscription_is_entitled
from database import get_db
from models import stripe_checkout_sessions, stripe_customers, stripe_subscriptions, stripe_webhook_events, usage_events, users

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/billing", tags=["billing"])
stripe_compat_router = APIRouter(prefix="/api/stripe", tags=["stripe"])

PLAN_LABELS = {"monthly": "Monthly", "six-month": "6-Month", "yearly": "12-Month"}
PLAN_PRICE_ENV = {"monthly": "STRIPE_PRICE_MONTHLY", "six-month": "STRIPE_PRICE_SIX_MONTH", "yearly": "STRIPE_PRICE_YEARLY"}
PLAN_PRICE_EXPECTATIONS = {
    "monthly": (1990, {("month", 1)}),
    "six-month": (9990, {("month", 6)}),
    "yearly": (14999, {("year", 1), ("month", 12)}),
}
PLAN_INTERVALS = {"monthly": ("month", 1), "six-month": ("month", 6), "yearly": ("year", 1)}
LIVE_STATUSES = ("incomplete", "trialing", "active", "past_due", "unpaid", "paused")
REPLACEABLE_STATUSES = ("canceled", "incomplete_expired", "incomplete")


class CheckoutRequest(BaseModel):
    plan_key: Literal["monthly", "six-month", "yearly"]


def _value(obj, key: str, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def _metadata_value(obj, key: str):
    return _value(_value(obj, "metadata", {}) or {}, key)


def _stripe_key() -> str:
    value = os.environ.get("STRIPE_SECRET_KEY", "").strip()
    if not value:
        raise HTTPException(status_code=503, detail="Stripe billing is not configured")
    return value


def _price_id(plan_key: str) -> str:
    price_id = os.environ.get(PLAN_PRICE_ENV[plan_key], "").strip()
    if not price_id.startswith("price_"):
        raise HTTPException(status_code=503, detail=f"The {PLAN_LABELS[plan_key]} Stripe Price is not configured")
    return price_id


def _frontend_url() -> str:
    value = os.environ.get("PUBLIC_FRONTEND_URL", "").strip().rstrip("/")
    parsed = urlparse(value)
    if parsed.scheme not in {"https", "http"} or not parsed.netloc or parsed.path or parsed.query or parsed.fragment:
        raise HTTPException(status_code=503, detail="PUBLIC_FRONTEND_URL must be configured as the frontend origin")
    if os.environ.get("APP_ENV", "development").lower() in {"prod", "production"} and parsed.scheme != "https":
        raise HTTPException(status_code=503, detail="PUBLIC_FRONTEND_URL must use HTTPS in production")
    return value


def _period_datetime(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return datetime.fromtimestamp(int(value), tz=timezone.utc)


def _validate_stripe_price(price, plan_key: str) -> None:
    recurring = _value(price, "recurring", {}) or {}
    amount, intervals = PLAN_PRICE_EXPECTATIONS[plan_key]
    if (
        not _value(price, "active", False)
        or str(_value(price, "currency", "")).lower() != "usd"
        or _value(price, "unit_amount") != amount
        or (_value(recurring, "interval"), int(_value(recurring, "interval_count", 1))) not in intervals
    ):
        raise HTTPException(status_code=503, detail=f"The configured Stripe Price for {plan_key} does not match the approved plan")


async def _stripe_customer_id(db: AsyncSession, user: dict, user_uuid: uuid.UUID, api_key: str) -> str:
    result = await db.execute(select(stripe_customers.c.stripe_customer_id).where(stripe_customers.c.user_id == user_uuid))
    existing = result.scalar_one_or_none()
    if existing:
        return existing
    # Preserve an existing individual Stripe customer link from a prior
    # subscription if its companion mapping row was not migrated.
    result = await db.execute(select(stripe_subscriptions.c.stripe_customer_id).where(
        stripe_subscriptions.c.user_id == user_uuid,
        stripe_subscriptions.c.stripe_customer_id.is_not(None),
    ).order_by(stripe_subscriptions.c.updated_at.desc()).limit(1))
    existing = result.scalar_one_or_none()
    if existing:
        await db.execute(pg_insert(stripe_customers).values(
            user_id=user_uuid, stripe_customer_id=existing
        ).on_conflict_do_nothing())
        await db.flush()
        owner_result = await db.execute(select(stripe_customers.c.user_id).where(
            stripe_customers.c.stripe_customer_id == existing
        ))
        if owner_result.scalar_one_or_none() != user_uuid:
            raise HTTPException(status_code=409, detail="The existing Stripe customer is linked to another user")
        return existing
    customer = await asyncio.to_thread(
        stripe.Customer.create,
        email=user.get("email"),
        name=user.get("name"),
        metadata={"user_id": str(user_uuid)},
        idempotency_key=f"smady-customer-{user_uuid}",
        api_key=api_key,
    )
    await db.execute(pg_insert(stripe_customers).values(user_id=user_uuid, stripe_customer_id=customer.id).on_conflict_do_nothing())
    await db.flush()
    result = await db.execute(select(stripe_customers.c.stripe_customer_id).where(stripe_customers.c.user_id == user_uuid))
    return result.scalar_one()


async def _live_subscription(db: AsyncSession, user_id: uuid.UUID):
    result = await db.execute(select(stripe_subscriptions).where(
        stripe_subscriptions.c.user_id == user_id,
        stripe_subscriptions.c.status.in_(LIVE_STATUSES),
    ).order_by(stripe_subscriptions.c.updated_at.desc()))
    return result.first()


@router.get("/plans")
async def get_plans():
    return {"plans": [{"key": key, "label": label, "configured": bool(os.environ.get(PLAN_PRICE_ENV[key], "").strip())} for key, label in PLAN_LABELS.items()]}


@router.get("/status")
async def billing_status(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    user_uuid = uuid.UUID(str(user["id"]))
    result = await db.execute(select(stripe_subscriptions).where(stripe_subscriptions.c.user_id == user_uuid).order_by(stripe_subscriptions.c.updated_at.desc()))
    rows = result.fetchall()
    row = next((item for item in rows if _subscription_is_entitled(item)), rows[0] if rows else None)
    customer_result = await db.execute(select(stripe_customers.c.stripe_customer_id).where(stripe_customers.c.user_id == user_uuid))
    stripe_customer_id = customer_result.scalar_one_or_none()
    return {
        "enforcement_enabled": subscription_access_enabled(),
        "has_access": _subscription_is_entitled(row) if row else not subscription_access_enabled(),
        "plan_key": row.plan_id if row else None,
        "plan_label": PLAN_LABELS.get(row.plan_id) if row else None,
        "billing_interval": row.billing_interval if row else None,
        "billing_interval_count": row.billing_interval_count if row else None,
        "status": row.status if row else "inactive",
        "current_period_end": row.current_period_end.isoformat() if row and row.current_period_end else None,
        "cancel_at_period_end": bool(row.cancel_at_period_end) if row else False,
        "grace_period_ends_at": row.grace_period_ends_at.isoformat() if row and row.grace_period_ends_at else None,
        "usage_limits": None,
        "can_manage": bool(stripe_customer_id),
        "has_subscription": bool(row and row.stripe_subscription_id),
    }


@router.get("/usage")
async def billing_usage(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    user_uuid = uuid.UUID(str(user["id"]))
    sub_result = await db.execute(select(stripe_subscriptions).where(
        stripe_subscriptions.c.user_id == user_uuid,
        stripe_subscriptions.c.status.in_(LIVE_STATUSES),
    ).order_by(stripe_subscriptions.c.updated_at.desc()).limit(1))
    subscription = sub_result.first()
    now = datetime.now(timezone.utc)
    start = subscription.current_period_start if subscription and subscription.current_period_start else now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = subscription.current_period_end if subscription and subscription.current_period_end else now
    totals = await db.execute(select(
        usage_events.c.activity_type, func.sum(usage_events.c.quantity).label("quantity")
    ).where(
        usage_events.c.user_id == user_uuid,
        usage_events.c.occurred_at >= start,
        usage_events.c.occurred_at < end,
    ).group_by(usage_events.c.activity_type))
    return {"period_start": start.isoformat(), "period_end": end.isoformat(),
            "usage": {row.activity_type: int(row.quantity or 0) for row in totals.fetchall()}}


@router.post("/checkout")
async def create_checkout_session(body: CheckoutRequest, user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    user_uuid = uuid.UUID(str(user["id"]))
    api_key = _stripe_key()
    price_id = _price_id(body.plan_key)
    frontend = _frontend_url()
    try:
        price = await asyncio.to_thread(stripe.Price.retrieve, price_id, api_key=api_key)
    except stripe.StripeError:
        logger.exception("Configured Stripe Price could not be retrieved for %s", body.plan_key)
        raise HTTPException(status_code=502, detail="The selected plan is temporarily unavailable")
    _validate_stripe_price(price, body.plan_key)
    intent_id = None
    try:
        user_lock = await db.execute(select(users.c.id).where(users.c.id == user_uuid).with_for_update())
        if not user_lock.scalar_one_or_none():
            raise HTTPException(status_code=401, detail="Authenticated user no longer exists")
        live = await _live_subscription(db, user_uuid)
        if live:
            raise HTTPException(status_code=409, detail="You already have an individual subscription. Manage it in billing settings.")

        intent_result = await db.execute(select(stripe_checkout_sessions).where(
            stripe_checkout_sessions.c.user_id == user_uuid,
            stripe_checkout_sessions.c.status.in_(("creating", "open")),
        ).order_by(stripe_checkout_sessions.c.created_at.desc()).limit(1))
        intent = intent_result.first()
        if intent and intent.plan_id != body.plan_key:
            raise HTTPException(status_code=409, detail="Finish or cancel your existing Checkout session before choosing another plan.")
        if intent and intent.stripe_session_url:
            await db.commit()
            return {"url": intent.stripe_session_url}
        if not intent:
            intent_id = uuid.uuid4()
            intent = {"id": intent_id, "user_id": user_uuid, "plan_id": body.plan_key, "idempotency_key": f"smady-checkout-{intent_id}", "status": "creating"}
            await db.execute(stripe_checkout_sessions.insert().values(**intent))
            await db.commit()
            intent = type("CheckoutIntent", (), intent)()
        else:
            intent_id = intent.id
            await db.commit()

        customer_id = await _stripe_customer_id(db, user, user_uuid, api_key)
        params = {
            "mode": "subscription",
            "customer": customer_id,
            "line_items": [{"price": price_id, "quantity": 1}],
            "client_reference_id": str(user_uuid),
            "metadata": {"user_id": str(user_uuid), "plan_id": body.plan_key},
            "subscription_data": {"metadata": {"user_id": str(user_uuid), "plan_id": body.plan_key}, "trial_period_days": 30},
            "success_url": f"{frontend}/billing?success=1&session_id={{CHECKOUT_SESSION_ID}}",
            "cancel_url": f"{frontend}/billing?checkout=cancelled",
            "allow_promotion_codes": True,
            "idempotency_key": intent.idempotency_key,
            "api_key": api_key,
        }
        session = await asyncio.to_thread(stripe.checkout.Session.create, **params)
        if not session.url:
            raise HTTPException(status_code=502, detail="Stripe did not return a Checkout URL")
        await db.execute(stripe_checkout_sessions.update().where(stripe_checkout_sessions.c.id == intent.id).values(
            stripe_session_id=session.id, stripe_session_url=session.url, status="open", updated_at=datetime.now(timezone.utc)))
        await db.commit()
        return {"url": session.url}
    except HTTPException:
        await db.rollback()
        raise
    except stripe.StripeError:
        await db.rollback()
        if intent_id:
            try:
                await db.execute(stripe_checkout_sessions.update().where(
                    stripe_checkout_sessions.c.id == intent_id,
                    stripe_checkout_sessions.c.status == "creating",
                ).values(status="failed", updated_at=datetime.now(timezone.utc)))
                await db.commit()
            except Exception:
                await db.rollback()
        logger.exception("Stripe Checkout session creation failed for user %s", user_uuid)
        raise HTTPException(status_code=502, detail="Unable to start Stripe Checkout")
    except Exception:
        await db.rollback()
        logger.exception("Could not start Checkout for user %s", user_uuid)
        raise HTTPException(status_code=502, detail="Billing checkout is temporarily unavailable")


@router.post("/portal")
async def create_billing_portal(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    user_uuid = uuid.UUID(str(user["id"]))
    result = await db.execute(select(stripe_customers.c.stripe_customer_id).where(stripe_customers.c.user_id == user_uuid))
    customer_id = result.scalar_one_or_none()
    if not customer_id:
        result = await db.execute(select(stripe_subscriptions.c.stripe_customer_id).where(
            stripe_subscriptions.c.user_id == user_uuid,
            stripe_subscriptions.c.stripe_customer_id.is_not(None),
        ).order_by(stripe_subscriptions.c.updated_at.desc()).limit(1))
        customer_id = result.scalar_one_or_none()
        if customer_id:
            await db.execute(pg_insert(stripe_customers).values(
                user_id=user_uuid, stripe_customer_id=customer_id
            ).on_conflict_do_nothing())
            owner_result = await db.execute(select(stripe_customers.c.user_id).where(
                stripe_customers.c.stripe_customer_id == customer_id
            ))
            if owner_result.scalar_one_or_none() != user_uuid:
                await db.rollback()
                raise HTTPException(status_code=409, detail="The existing Stripe customer is linked to another user")
            await db.commit()
    if not customer_id:
        raise HTTPException(status_code=404, detail="No Stripe customer is linked to this user")
    try:
        session = await asyncio.to_thread(stripe.billing_portal.Session.create, customer=customer_id,
            return_url=f"{_frontend_url()}/billing", api_key=_stripe_key())
    except stripe.StripeError:
        raise HTTPException(status_code=502, detail="Stripe could not open billing management")
    return {"url": session.url}


async def _verified_owner(db: AsyncSession, user_value, stripe_customer_id: str | None):
    try:
        user_uuid = uuid.UUID(str(user_value))
    except (TypeError, ValueError):
        return None
    if not stripe_customer_id:
        return None
    result = await db.execute(select(stripe_customers.c.user_id).where(
        stripe_customers.c.user_id == user_uuid,
        stripe_customers.c.stripe_customer_id == stripe_customer_id,
    ))
    return result.scalar_one_or_none()


async def _sync_subscription(db: AsyncSession, subscription, event_created: int) -> None:
    sub_id = _value(subscription, "id")
    customer_id = _value(subscription, "customer")
    if customer_id and not isinstance(customer_id, str):
        customer_id = _value(customer_id, "id")
    result = await db.execute(select(stripe_subscriptions).where(stripe_subscriptions.c.stripe_subscription_id == sub_id))
    existing = result.first()
    owner = existing.user_id if existing else await _verified_owner(db, _metadata_value(subscription, "user_id"), customer_id)
    if not sub_id or not owner:
        logger.warning("Ignoring Stripe subscription event without a verified user/customer association")
        return
    if existing and existing.stripe_customer_id and customer_id != existing.stripe_customer_id:
        logger.error("Ignoring Stripe subscription event whose customer does not match stored owner")
        return
    last_event = getattr(existing, "last_event_created", None) if existing else None
    if last_event is not None and int(event_created) < int(last_event):
        return

    items = _value(_value(subscription, "items", {}), "data", []) or []
    first = items[0] if items else None
    price = _value(first, "price", {}) if first else {}
    price_id = _value(price, "id") or (existing.stripe_price_id if existing else None)
    plan_id = _metadata_value(subscription, "plan_id") or (existing.plan_id if existing else None)
    if plan_id not in PLAN_LABELS:
        plan_id = next((plan for plan, env in PLAN_PRICE_ENV.items() if os.environ.get(env) == price_id), None)
    recurring = _value(price, "recurring", {}) or {}
    interval = _value(recurring, "interval")
    interval_count = _value(recurring, "interval_count")
    if not interval and plan_id in PLAN_INTERVALS:
        interval, interval_count = PLAN_INTERVALS[plan_id]
    period_start = _value(subscription, "current_period_start") or (_value(first, "current_period_start") if first else None)
    period_end = _value(subscription, "current_period_end") or (_value(first, "current_period_end") if first else None)
    status = _value(subscription, "status", "unknown")
    grace = existing.grace_period_ends_at if existing else None
    if status == "past_due" and grace is None:
        try:
            grace_days = min(30, max(0, int(os.environ.get("STRIPE_PAYMENT_GRACE_DAYS", "0"))))
        except ValueError:
            grace_days = 0
        grace = datetime.now(timezone.utc) + timedelta(days=grace_days) if grace_days else None
    values = {
        "user_id": owner,
        "stripe_subscription_id": sub_id,
        "stripe_customer_id": customer_id,
        "stripe_price_id": price_id,
        "plan_id": plan_id,
        "billing_interval": interval or (existing.billing_interval if existing else None),
        "billing_interval_count": interval_count or (existing.billing_interval_count if existing else None),
        "status": status,
        "trial_start": _period_datetime(_value(subscription, "trial_start")),
        "trial_end": _period_datetime(_value(subscription, "trial_end")),
        "current_period_start": _period_datetime(period_start),
        "current_period_end": _period_datetime(period_end),
        "subscription_start": _period_datetime(_value(subscription, "start_date")) or _period_datetime(period_start),
        "cancel_at_period_end": bool(_value(subscription, "cancel_at_period_end", False)),
        "cancel_at": _period_datetime(_value(subscription, "cancel_at")),
        "canceled_at": _period_datetime(_value(subscription, "canceled_at")),
        "ended_at": _period_datetime(_value(subscription, "ended_at")),
        "grace_period_ends_at": grace,
        "last_event_created": int(event_created),
        "updated_at": datetime.now(timezone.utc),
    }
    stmt = pg_insert(stripe_subscriptions).values(**values).on_conflict_do_update(
        index_elements=[stripe_subscriptions.c.stripe_subscription_id],
        set_={key: value for key, value in values.items() if key != "stripe_subscription_id"},
        where=or_(stripe_subscriptions.c.last_event_created.is_(None), stripe_subscriptions.c.last_event_created <= int(event_created)),
    )
    await db.execute(stmt)
    await db.execute(pg_insert(stripe_customers).values(user_id=owner, stripe_customer_id=customer_id).on_conflict_do_nothing())


async def _checkout_completed(db: AsyncSession, session, event_created: int):
    stripe_session_id = _value(session, "id")
    customer_id = _value(session, "customer")
    if customer_id and not isinstance(customer_id, str):
        customer_id = _value(customer_id, "id")
    user_uuid = await _verified_owner(db, _value(session, "client_reference_id") or _metadata_value(session, "user_id"), customer_id)
    if not user_uuid:
        logger.error("Ignoring Checkout completion with an unverified user/customer association")
        return
    subscription_id = _value(session, "subscription")
    if subscription_id and not isinstance(subscription_id, str):
        subscription_id = _value(subscription_id, "id")
    plan_id = _metadata_value(session, "plan_id")
    billing_interval, billing_interval_count = PLAN_INTERVALS.get(plan_id, (None, None))
    await db.execute(stripe_checkout_sessions.update().where(
        stripe_checkout_sessions.c.stripe_session_id == stripe_session_id,
        stripe_checkout_sessions.c.user_id == user_uuid,
    ).values(status="complete", updated_at=datetime.now(timezone.utc)))
    if not subscription_id:
        return
    await db.execute(pg_insert(stripe_subscriptions).values(
        user_id=user_uuid, stripe_subscription_id=subscription_id,
        stripe_customer_id=customer_id,
        stripe_price_id=os.environ.get(PLAN_PRICE_ENV[plan_id], "").strip() or None if plan_id in PLAN_LABELS else None,
        plan_id=plan_id, billing_interval=billing_interval,
        billing_interval_count=billing_interval_count, status="incomplete",
    ).on_conflict_do_nothing(index_elements=[stripe_subscriptions.c.stripe_subscription_id]))


@router.post("/webhook")
@stripe_compat_router.post("/webhook")
async def stripe_webhook(request: Request, stripe_signature: str | None = Header(default=None, alias="Stripe-Signature"), db: AsyncSession = Depends(get_db)):
    secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "").strip()
    if not secret:
        raise HTTPException(status_code=503, detail="Stripe webhook verification is not configured")
    if not stripe_signature:
        raise HTTPException(status_code=400, detail="Missing Stripe-Signature header")
    try:
        event = stripe.Webhook.construct_event(await request.body(), stripe_signature, secret)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid Stripe webhook signature or payload")
    event_id, event_type = _value(event, "id"), _value(event, "type", "")
    event_created = int(_value(event, "created", 0) or 0)
    if not event_id:
        raise HTTPException(status_code=400, detail="Stripe event ID is missing")
    event_object = _value(_value(event, "data", {}), "object", {})
    try:
        claim = pg_insert(stripe_webhook_events).values(event_id=event_id, event_type=event_type, stripe_created=event_created).on_conflict_do_nothing(index_elements=[stripe_webhook_events.c.event_id]).returning(stripe_webhook_events.c.event_id)
        if not (await db.execute(claim)).scalar_one_or_none():
            await db.rollback()
            return {"received": True, "duplicate": True}
        if event_type in {"customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted"}:
            await _sync_subscription(db, event_object, event_created)
        elif event_type in {"checkout.session.completed", "checkout.session.async_payment_succeeded"}:
            await _checkout_completed(db, event_object, event_created)
        elif event_type == "checkout.session.async_payment_failed":
            await db.execute(stripe_checkout_sessions.update().where(
                stripe_checkout_sessions.c.stripe_session_id == _value(event_object, "id")
            ).values(status="expired", updated_at=datetime.now(timezone.utc)))
        elif event_type in {"invoice.paid", "invoice.payment_succeeded", "invoice.payment_failed", "invoice.payment_action_required"}:
            parent = _value(_value(event_object, "parent", {}) or {}, "subscription_details", {}) or {}
            subscription_id = _value(event_object, "subscription") or _value(parent, "subscription")
            if subscription_id and not isinstance(subscription_id, str):
                subscription_id = _value(subscription_id, "id")
            if subscription_id:
                failed = event_type in {"invoice.payment_failed", "invoice.payment_action_required"}
                values = {"status": "past_due" if failed else "active", "last_event_created": event_created, "updated_at": datetime.now(timezone.utc)}
                invoice_lines = _value(_value(event_object, "lines", {}) or {}, "data", []) or []
                if invoice_lines:
                    invoice_period = _value(invoice_lines[0], "period", {}) or {}
                    invoice_start = _period_datetime(_value(invoice_period, "start"))
                    invoice_end = _period_datetime(_value(invoice_period, "end"))
                    if invoice_start:
                        values["current_period_start"] = invoice_start
                    if invoice_end:
                        values["current_period_end"] = invoice_end
                if failed:
                    grace_days = min(30, max(0, int(os.environ.get("STRIPE_PAYMENT_GRACE_DAYS", "0"))))
                    values["grace_period_ends_at"] = func.coalesce(stripe_subscriptions.c.grace_period_ends_at, datetime.now(timezone.utc) + timedelta(days=grace_days)) if grace_days else None
                else:
                    values["grace_period_ends_at"] = None
                await db.execute(update(stripe_subscriptions).where(
                    stripe_subscriptions.c.stripe_subscription_id == subscription_id,
                    stripe_subscriptions.c.status.not_in(("canceled", "incomplete_expired", "incomplete")),
                    or_(stripe_subscriptions.c.last_event_created.is_(None), stripe_subscriptions.c.last_event_created <= event_created),
                ).values(**values))
        await db.commit()
    except HTTPException:
        await db.rollback()
        raise
    except Exception:
        await db.rollback()
        logger.exception("Stripe event %s processing failed", event_id)
        raise HTTPException(status_code=500, detail="Stripe event could not be saved")
    return {"received": True}
