import asyncio
import ipaddress
import json
import logging
import os
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.parse import urlparse

import stripe
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import select, update, insert, func
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from auth import user_has_subscription_access, get_current_user, subscription_access_enabled
from database import get_db
from models import stripe_customers, stripe_subscriptions, stripe_webhook_events, lead_results, outreach_campaigns, outreach_emails, users


router = APIRouter(prefix="/api/billing", tags=["billing"])
logger = logging.getLogger(__name__)

PLAN_LABELS = {
    "monthly": "Monthly",
    "six-month": "Six-Month",
    "yearly": "12-Month",
}
PLAN_PRICE_ENV = {
    "monthly": "STRIPE_PRICE_MONTHLY",
    "six-month": "STRIPE_PRICE_SIX_MONTH",
    "yearly": "STRIPE_PRICE_YEARLY",
}
PLAN_PRICES = {
    "monthly": (1990, "month", 1),
    "six-month": (9990, "month", 6),
    "yearly": (14999, "year", 1),
}
TRIAL_DAYS = 30
REPLACEABLE_SUBSCRIPTION_STATUSES = {"canceled", "incomplete_expired"}


class CheckoutRequest(BaseModel):
    plan_key: Literal["monthly", "six-month", "yearly"]


def _stripe_key() -> str:
    key = os.environ.get("STRIPE_SECRET_KEY", "").strip()
    if not key:
        raise HTTPException(status_code=503, detail="Stripe billing is not configured")
    return key


def _stripe_price_id(plan_key: str) -> str:
    value = os.environ.get(PLAN_PRICE_ENV[plan_key], "").strip()
    if not value:
        raise HTTPException(status_code=503, detail=f"The {PLAN_LABELS[plan_key]} plan is not configured in Stripe")
    return value


def _normalized_frontend_origin(value: str, *, production: bool) -> str | None:
    value = value.strip()
    if not value or any(character.isspace() for character in value):
        return None
    try:
        parsed = urlparse(value)
        hostname = parsed.hostname
        port = parsed.port
    except ValueError:
        return None

    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or (production and scheme != "https"):
        return None
    if not parsed.netloc or not hostname or parsed.username is not None or parsed.password is not None:
        return None
    if parsed.path or parsed.query or parsed.fragment or "?" in value or "#" in value or "%" in parsed.netloc:
        return None
    if parsed.netloc.endswith(":"):
        return None

    try:
        address = ipaddress.ip_address(hostname)
        normalized_host = f"[{address.compressed}]" if address.version == 6 else address.compressed
    except ValueError:
        try:
            normalized_host = hostname.encode("idna").decode("ascii").lower()
        except UnicodeError:
            return None
        labels = normalized_host.split(".")
        if not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels):
            return None

    if port is not None and not (
        (scheme == "https" and port == 443) or (scheme == "http" and port == 80)
    ):
        normalized_host = f"{normalized_host}:{port}"
    return f"{scheme}://{normalized_host}"


def _frontend_url() -> str:
    value = os.environ.get("PUBLIC_FRONTEND_URL", "").strip()
    production = os.environ.get("APP_ENV", "development").strip().lower() in {"prod", "production"}
    normalized = _normalized_frontend_origin(value, production=production)
    if normalized is None:
        raise HTTPException(
            status_code=503,
            detail="PUBLIC_FRONTEND_URL must be configured as the frontend origin (scheme and host only)",
        )
    return value


def _allowed_frontend_origins(frontend_url: str) -> set[str]:
    configured = os.environ.get("ALLOWED_FRONTEND_ORIGINS", "")
    values = [value.strip() for value in configured.split(",")]
    production = os.environ.get("APP_ENV", "development").strip().lower() in {"prod", "production"}
    if not configured.strip() or any(not value for value in values):
        raise HTTPException(status_code=503, detail="ALLOWED_FRONTEND_ORIGINS must list valid frontend origins")

    allowed = set()
    for value in values:
        normalized = _normalized_frontend_origin(value, production=production)
        if normalized is None:
            raise HTTPException(status_code=503, detail="ALLOWED_FRONTEND_ORIGINS contains an invalid frontend origin")
        allowed.add(normalized)

    canonical = _normalized_frontend_origin(frontend_url, production=production)
    if canonical not in allowed:
        raise HTTPException(status_code=503, detail="PUBLIC_FRONTEND_URL must be included in ALLOWED_FRONTEND_ORIGINS")
    return allowed


def _checkout_frontend_origin(origin: str | None, frontend_url: str, allowed_origins: set[str]) -> str:
    if origin is None:
        return frontend_url
    if origin != origin.strip():
        raise HTTPException(status_code=409, detail=f"Start billing from an allowed SMADY site: {frontend_url}")
    production = os.environ.get("APP_ENV", "development").strip().lower() in {"prod", "production"}
    normalized = _normalized_frontend_origin(origin, production=production)
    if normalized is None or normalized not in allowed_origins:
        raise HTTPException(
            status_code=409,
            detail=f"Start billing from an allowed SMADY site: {frontend_url}",
        )
    return origin.strip()


def _value(obj, key: str, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _metadata_value(obj, key: str):
    metadata = _value(obj, "metadata", {}) or {}
    return _value(metadata, key)


def _period_datetime(value):
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    return datetime.fromtimestamp(int(value), tz=timezone.utc)


def _grace_period_days() -> int:
    try:
        days = int(os.environ.get("STRIPE_PAYMENT_GRACE_DAYS", "0"))
    except ValueError as error:
        raise RuntimeError("STRIPE_PAYMENT_GRACE_DAYS must be a whole number from 0 to 30") from error
    if days < 0 or days > 30:
        raise RuntimeError("STRIPE_PAYMENT_GRACE_DAYS must be a whole number from 0 to 30")
    return days


async def _subscription_row(db: AsyncSession, user_id):
    user_uuid = user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id))
    result = await db.execute(
        select(stripe_subscriptions)
        .where(stripe_subscriptions.c.user_id == user_uuid)
        .order_by(stripe_subscriptions.c.updated_at.desc())
        .limit(1)
    )
    return result.first()


async def _verify_stripe_price(plan_key: str, price_id: str, api_key: str) -> None:
    expected_amount, expected_interval, expected_count = PLAN_PRICES[plan_key]
    price = await asyncio.to_thread(stripe.Price.retrieve, price_id, api_key=api_key)
    recurring = _value(price, "recurring", {}) or {}
    if (
        not _value(price, "active", False)
        or _value(price, "currency", "").lower() != "usd"
        or _value(price, "unit_amount") != expected_amount
        or _value(recurring, "interval") != expected_interval
        or int(_value(recurring, "interval_count", 1) or 1) != expected_count
    ):
        raise HTTPException(status_code=503, detail=f"The configured {PLAN_LABELS[plan_key]} Stripe price does not match Smady pricing")


def _plan_usage_limits(plan_key: str) -> dict[str, int] | None:
    raw = os.environ.get("BILLING_USAGE_LIMITS_JSON", "").strip()
    if not raw:
        return None
    try:
        values = json.loads(raw).get(plan_key)
        if not isinstance(values, dict):
            return None
        limits = {key: values[key] for key in ("leads", "emails")}
        if any(type(value) is not int or value < 1 for value in limits.values()):
            return None
        return limits
    except (ValueError, TypeError, KeyError, AttributeError):
        return None


async def enforce_usage_limit(db: AsyncSession, user_id, metric: str, requested: int) -> int:
    """Lock the account row, check the current subscription-period quota, return remaining units."""
    if metric not in {"leads", "emails"} or requested < 0:
        raise ValueError("Invalid billing usage request")
    if not subscription_access_enabled():
        return 500
    user_uuid = user_id if isinstance(user_id, uuid.UUID) else uuid.UUID(str(user_id))
    await db.execute(select(users.c.id).where(users.c.id == user_uuid).with_for_update())
    row = await _subscription_row(db, user_uuid)
    if not row or not _subscription_entitled_for_usage(row):
        raise HTTPException(status_code=402, detail={"code": "subscription_required", "message": "An active subscription is required."})
    limits = row.usage_limits or _plan_usage_limits(row.plan_key)
    if not limits or metric not in limits:
        raise HTTPException(status_code=503, detail="Subscription usage limits are not configured. Contact support.")
    start = row.current_period_start or row.created_at or datetime.now(timezone.utc)
    if metric == "leads":
        result = await db.execute(
            select(func.coalesce(func.sum(lead_results.c.total_count), 0)).where(
                lead_results.c.user_id == str(user_uuid),
                lead_results.c.created_at >= int(start.timestamp() * 1000),
            )
        )
    else:
        sent_result = await db.execute(
            select(func.count()).select_from(outreach_campaigns.join(
                outreach_emails, outreach_emails.c.campaign_id == outreach_campaigns.c.id,
            )).where(
                outreach_campaigns.c.user_id == user_uuid,
                outreach_campaigns.c.created_at >= start,
                outreach_campaigns.c.status != "Queued",
                outreach_emails.c.status == "sent",
                outreach_emails.c.sent_at >= start,
            )
        )
        reserved_result = await db.execute(
            select(func.coalesce(func.sum(outreach_campaigns.c.leads_count), 0)).where(
                outreach_campaigns.c.user_id == user_uuid,
                outreach_campaigns.c.created_at >= start,
                outreach_campaigns.c.status == "Queued",
            )
        )
        used = int(sent_result.scalar() or 0) + int(reserved_result.scalar() or 0)
    if metric == "leads":
        used = int(result.scalar() or 0)
    remaining = max(0, int(limits[metric]) - used)
    if requested > remaining:
        raise HTTPException(
            status_code=402,
            detail={"code": "usage_limit_exceeded", "metric": metric, "limit": limits[metric], "used": used, "remaining": remaining},
        )
    return remaining


def _subscription_entitled_for_usage(row) -> bool:
    from auth import _subscription_is_entitled
    return _subscription_is_entitled(row)


@router.get("/plans")
async def get_plans():
    return {
        "plans": [
            {
                "key": key,
                "label": label,
                "configured": bool(os.environ.get(PLAN_PRICE_ENV[key], "").strip() and _plan_usage_limits(key)),
                "amount_cents": PLAN_PRICES[key][0],
                "currency": "usd",
                "trial_days": TRIAL_DAYS,
            }
            for key, label in PLAN_LABELS.items()
        ]
    }


@router.get("/status")
async def billing_status(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    row = await _subscription_row(db, user.get("id")) if user.get("id") else None
    has_access = await user_has_subscription_access(db, user.get("id"))
    return {
        "enforcement_enabled": subscription_access_enabled(),
        "has_access": has_access,
        "subscription_entitled": bool(row and _subscription_entitled_for_usage(row)),
        "plan_key": row.plan_key if row else None,
        "plan_label": PLAN_LABELS.get(row.plan_key) if row else None,
        "status": row.status if row else "inactive",
        "current_period_end": row.current_period_end.isoformat() if row and row.current_period_end else None,
        "cancel_at_period_end": bool(row.cancel_at_period_end) if row else False,
        "grace_period_ends_at": row.grace_period_ends_at.isoformat() if row and row.grace_period_ends_at else None,
        "usage_limits": (row.usage_limits or _plan_usage_limits(row.plan_key)) if row else None,
        "usage_limits_configured": bool(row and (row.usage_limits or _plan_usage_limits(row.plan_key))),
        "can_manage": bool(row and row.stripe_customer_id),
        "has_subscription": bool(row and row.stripe_subscription_id),
    }


@router.post("/checkout")
async def create_checkout_session(
    body: CheckoutRequest,
    request: Request,
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if not user.get("id"):
        raise HTTPException(status_code=400, detail="This account cannot be linked to a subscription")

    api_key = _stripe_key()
    price_id = _stripe_price_id(body.plan_key)
    usage_limits = _plan_usage_limits(body.plan_key)
    if not usage_limits:
        raise HTTPException(status_code=503, detail="Billing usage limits are not configured for this plan")
    try:
        await _verify_stripe_price(body.plan_key, price_id, api_key)
    except stripe.StripeError as error:
        raise HTTPException(status_code=502, detail="Stripe could not verify the selected plan price") from error
    frontend_url = _frontend_url()
    allowed_origins = _allowed_frontend_origins(frontend_url)
    checkout_origin = _checkout_frontend_origin(request.headers.get("origin"), frontend_url, allowed_origins)
    user_uuid = uuid.UUID(str(user["id"]))

    try:
        await db.execute(select(users.c.id).where(users.c.id == user_uuid).with_for_update())
        row = await _subscription_row(db, user_uuid)
        if row and row.stripe_subscription_id and row.status not in REPLACEABLE_SUBSCRIPTION_STATUSES:
            raise HTTPException(status_code=409, detail="Manage the existing subscription in the billing portal")
        customer_result = await db.execute(select(stripe_customers).where(stripe_customers.c.user_id == user_uuid).with_for_update())
        customer_row = customer_result.first()
        stripe_customer_id = customer_row.stripe_customer_id if customer_row else None
        if not stripe_customer_id:
            stripe_customer = await asyncio.to_thread(
                stripe.Customer.create,
                email=user["email"],
                name=user.get("full_name") or user.get("email"),
                metadata={"user_id": str(user_uuid)},
                api_key=api_key,
            )
            stripe_customer_id = stripe_customer.id
            await db.execute(insert(stripe_customers).values(
                user_id=user_uuid, stripe_customer_id=stripe_customer_id, trial_consumed=False,
            ))

        prior_subscription = await db.execute(
            select(stripe_subscriptions.c.id).where(stripe_subscriptions.c.user_id == user_uuid).limit(1)
        )
        now = datetime.now(timezone.utc)
        trial_claimed_until = _value(customer_row, "trial_claimed_until") if customer_row else None
        pending_trial = bool(trial_claimed_until and trial_claimed_until > now)
        if pending_trial:
            if _value(customer_row, "trial_claimed_plan_key") != body.plan_key:
                raise HTTPException(status_code=409, detail="A free-trial checkout is already open for this account")
            pending_session = await asyncio.to_thread(
                stripe.checkout.Session.retrieve, _value(customer_row, "trial_checkout_session_id"), api_key=api_key,
            )
            if _value(pending_session, "status") == "open" and _value(pending_session, "url"):
                return {"url": _value(pending_session, "url")}
            if _value(pending_session, "status") == "complete":
                raise HTTPException(status_code=409, detail="Stripe is still confirming this subscription")
        is_trial_eligible = prior_subscription.first() is None and not bool(_value(customer_row, "trial_consumed", False))

        session = await asyncio.to_thread(
            stripe.checkout.Session.create,
            mode="subscription",
            customer=stripe_customer_id,
            client_reference_id=str(user_uuid),
            line_items=[{"price": price_id, "quantity": 1}],
            success_url=f"{checkout_origin}/billing?success=1&session_id={{CHECKOUT_SESSION_ID}}",
            cancel_url=f"{checkout_origin}/billing?checkout=cancelled",
            metadata={"user_id": str(user_uuid), "plan_key": body.plan_key, "trial_offer": "true" if is_trial_eligible else "false"},
            subscription_data={
                "metadata": {"user_id": str(user_uuid), "plan_key": body.plan_key, "trial_offer": "true" if is_trial_eligible else "false"},
                **({"trial_period_days": TRIAL_DAYS} if is_trial_eligible else {}),
            },
            allow_promotion_codes=True,
            api_key=api_key,
        )
        if is_trial_eligible:
            expires_at = _period_datetime(_value(session, "expires_at")) or (datetime.now(timezone.utc) + timedelta(hours=24))
            await db.execute(update(stripe_customers).where(stripe_customers.c.user_id == user_uuid).values(
                trial_checkout_session_id=_value(session, "id"),
                trial_claimed_plan_key=body.plan_key,
                trial_claimed_until=expires_at,
            ))
        await db.commit()
    except HTTPException:
        raise
    except stripe.StripeError:
        await db.rollback()
        raise HTTPException(status_code=502, detail="Stripe could not start checkout. Please try again.")
    except Exception:
        await db.rollback()
        raise HTTPException(status_code=502, detail="Billing checkout is temporarily unavailable")

    return {"url": session.url}


@router.post("/portal")
async def create_billing_portal(
    user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    user_id = user.get("id")
    if not user_id:
        raise HTTPException(status_code=404, detail="No account is linked to Stripe")
    result = await db.execute(select(stripe_customers).where(stripe_customers.c.user_id == uuid.UUID(str(user_id))))
    row = result.first()
    if not row or not row.stripe_customer_id:
        raise HTTPException(status_code=404, detail="No Stripe customer is linked to this account")
    try:
        session = await asyncio.to_thread(
            stripe.billing_portal.Session.create,
            customer=row.stripe_customer_id,
            return_url=f"{_frontend_url()}/billing",
            api_key=_stripe_key(),
        )
    except HTTPException:
        raise
    except stripe.StripeError:
        raise HTTPException(status_code=502, detail="Stripe could not open billing management")
    return {"url": session.url}


async def _sync_subscription(
    db: AsyncSession,
    subscription,
    *,
    event_created: int,
    expected_customer_id: str | None = None,
    expected_stripe_customer_id: str | None = None,
) -> None:
    user_id = _metadata_value(subscription, "user_id")
    stripe_customer_id = _value(subscription, "customer")
    if stripe_customer_id and not isinstance(stripe_customer_id, str):
        stripe_customer_id = _value(stripe_customer_id, "id")

    metadata_uuid = None
    if user_id:
        try:
            metadata_uuid = uuid.UUID(str(user_id))
        except ValueError:
            raise RuntimeError("Stripe subscription has invalid user metadata")
    if expected_customer_id and metadata_uuid and metadata_uuid != uuid.UUID(str(expected_customer_id)):
        raise RuntimeError("Checkout Session and Stripe Subscription user metadata disagree")
    if expected_customer_id and not metadata_uuid:
        metadata_uuid = uuid.UUID(str(expected_customer_id))
    if expected_stripe_customer_id and stripe_customer_id != expected_stripe_customer_id:
        raise RuntimeError("Checkout Session and Stripe Subscription customers disagree")

    if not stripe_customer_id:
        raise RuntimeError("Stripe Subscription is missing its Stripe Customer")
    result = await db.execute(
        select(stripe_customers).where(stripe_customers.c.stripe_customer_id == stripe_customer_id)
    )
    user_row = result.first()
    if not user_row:
        raise RuntimeError("Stripe Customer is not linked to a Smady user")
    if metadata_uuid and metadata_uuid != user_row.user_id:
        raise RuntimeError("Stripe Customer is linked to a different user")
    user_uuid = user_row.user_id
    if not user_uuid:
        raise RuntimeError("Stripe Subscription could not be associated with a user")
    if expected_customer_id and str(user_uuid) != str(expected_customer_id):
        raise RuntimeError("Stripe Subscription is associated with a different user")
    if expected_stripe_customer_id and user_row.stripe_customer_id != expected_stripe_customer_id:
        raise RuntimeError("Stripe Customer does not match the user billing record")

    existing_result = await db.execute(
        select(stripe_subscriptions).where(stripe_subscriptions.c.stripe_subscription_id == _value(subscription, "id"))
    )
    existing = existing_result.first()
    if existing and existing.user_id != user_uuid:
        raise RuntimeError("Stripe Subscription is already owned by a different user")

    status = _value(subscription, "status", "incomplete")

    items = _value(_value(subscription, "items", {}), "data", []) or []
    first_item = items[0] if items else None
    price = _value(first_item, "price", {}) if first_item else {}
    price_id = _value(price, "id") or (existing.stripe_price_id if existing else None)
    metadata_plan_key = _metadata_value(subscription, "plan_key") or (existing.plan_key if existing else None)
    price_plan_key = next((key for key, env_name in PLAN_PRICE_ENV.items() if os.environ.get(env_name) == price_id), None)
    if metadata_plan_key and price_plan_key and metadata_plan_key != price_plan_key:
        raise RuntimeError("Stripe Subscription plan metadata does not match its Stripe Price")
    plan_key = price_plan_key or metadata_plan_key
    if plan_key not in PLAN_LABELS:
        raise RuntimeError("Stripe Subscription Price is not mapped to a configured plan")

    grace_period_ends_at = None
    if status == "past_due":
        grace_period_ends_at = existing.grace_period_ends_at if existing else None
        if grace_period_ends_at is None:
            grace_period_ends_at = datetime.now(timezone.utc) + timedelta(days=_grace_period_days())

    period_start = _value(subscription, "current_period_start")
    period_end = _value(subscription, "current_period_end")
    if first_item:
        period_start = period_start or _value(first_item, "current_period_start")
        period_end = period_end or _value(first_item, "current_period_end")

    updates = {
        "user_id": user_uuid,
        "stripe_customer_id": stripe_customer_id or (existing.stripe_customer_id if existing else None),
        "stripe_subscription_id": _value(subscription, "id"),
        "stripe_price_id": price_id,
        "plan_id": plan_key,
        "plan_key": plan_key,
        "status": status,
        "current_period_start": _period_datetime(period_start),
        "current_period_end": _period_datetime(period_end),
        "grace_period_ends_at": grace_period_ends_at,
        "usage_limits": _plan_usage_limits(plan_key) if plan_key in PLAN_LABELS else None,
        "cancel_at_period_end": bool(_value(subscription, "cancel_at_period_end", False)),
        "updated_at": datetime.now(timezone.utc),
    }
    if existing:
        await db.execute(
            stripe_subscriptions.update()
            .where(
                stripe_subscriptions.c.stripe_subscription_id == updates["stripe_subscription_id"],
                stripe_subscriptions.c.last_event_created <= event_created,
            )
            .values(**{**updates, "last_event_created": event_created})
        )
    else:
        await db.execute(insert(stripe_subscriptions).values(**{**updates, "last_event_created": event_created}))
    if status == "trialing":
        await db.execute(
            update(stripe_customers).where(stripe_customers.c.user_id == user_uuid).values(
                trial_consumed=True,
                trial_checkout_session_id=None,
                trial_claimed_plan_key=None,
                trial_claimed_until=None,
            )
        )


async def _fetch_and_sync_subscription(
    db: AsyncSession,
    subscription_id: str,
    *,
    event_created: int,
    expected_customer_id: str | None = None,
    expected_stripe_customer_id: str | None = None,
) -> None:
    subscription = await asyncio.to_thread(
        stripe.Subscription.retrieve,
        subscription_id,
        api_key=_stripe_key(),
    )
    await _sync_subscription(
        db,
        subscription,
        event_created=event_created,
        expected_customer_id=expected_customer_id,
        expected_stripe_customer_id=expected_stripe_customer_id,
    )


@router.post("/webhook")
async def stripe_webhook(
    request: Request,
    stripe_signature: str | None = Header(default=None, alias="Stripe-Signature"),
    db: AsyncSession = Depends(get_db),
):
    secret = os.environ.get("STRIPE_WEBHOOK_SECRET", "").strip()
    if not secret:
        raise HTTPException(status_code=503, detail="Stripe webhook verification is not configured")
    if not stripe_signature:
        raise HTTPException(status_code=400, detail="Missing Stripe signature")
    try:
        event = stripe.Webhook.construct_event(await request.body(), stripe_signature, secret)
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid Stripe webhook signature or payload")

    event_type = _value(event, "type", "")
    event_object = _value(_value(event, "data", {}), "object", {})
    event_id = _value(event, "id")
    if not event_id:
        raise HTTPException(status_code=400, detail="Invalid Stripe event")
    supported_events = {
        "checkout.session.completed",
        "checkout.session.expired",
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
        "invoice.payment_failed",
        "invoice.payment_succeeded",
    }
    if event_type not in supported_events:
        return {"received": True}

    event_created = int(_value(event, "created", 0) or 0)
    try:
        inserted = await db.execute(
            pg_insert(stripe_webhook_events)
            .values(event_id=event_id, event_type=event_type)
            .on_conflict_do_nothing(index_elements=[stripe_webhook_events.c.event_id])
            .returning(stripe_webhook_events.c.event_id)
        )
        if inserted.scalar_one_or_none() is None:
            await db.rollback()
            return {"received": True, "duplicate": True}

        if event_type in {"customer.subscription.created", "customer.subscription.updated", "customer.subscription.deleted"}:
            await _sync_subscription(db, event_object, event_created=event_created)
        elif event_type == "checkout.session.completed":
            subscription_id = _value(event_object, "subscription")
            if isinstance(subscription_id, dict):
                subscription_id = subscription_id.get("id")
            session_customer_id = _value(event_object, "customer")
            if isinstance(session_customer_id, dict):
                session_customer_id = session_customer_id.get("id")
            expected_user_id = _metadata_value(event_object, "user_id")
            if not subscription_id or not expected_user_id:
                raise RuntimeError("Completed Checkout Session is missing subscription/user association")
            await _fetch_and_sync_subscription(
                db,
                subscription_id,
                event_created=event_created,
                expected_customer_id=expected_user_id,
                expected_stripe_customer_id=session_customer_id,
            )
        elif event_type == "checkout.session.expired":
            user_id = _metadata_value(event_object, "user_id")
            session_id = _value(event_object, "id")
            if user_id and session_id:
                try:
                    user_uuid = uuid.UUID(str(user_id))
                except ValueError as error:
                    raise RuntimeError("Expired Checkout Session has invalid user metadata") from error
                await db.execute(
                    update(stripe_customers)
                    .where(
                        stripe_customers.c.user_id == user_uuid,
                        stripe_customers.c.trial_checkout_session_id == session_id,
                        stripe_customers.c.trial_consumed.is_(False),
                    )
                    .values(trial_checkout_session_id=None, trial_claimed_plan_key=None, trial_claimed_until=None)
                )
        elif event_type in {"invoice.payment_failed", "invoice.payment_succeeded"}:
            subscription_id = _value(event_object, "subscription")
            if not subscription_id:
                parent = _value(event_object, "parent", {}) or {}
                details = _value(parent, "subscription_details", {}) or {}
                subscription_id = _value(details, "subscription")
            if isinstance(subscription_id, dict):
                subscription_id = subscription_id.get("id")
            if subscription_id:
                await _fetch_and_sync_subscription(db, subscription_id, event_created=event_created)
        await db.commit()
    except Exception as error:
        await db.rollback()
        logger.error(
            "Stripe webhook processing failed (event_id=%s, event_type=%s, error_type=%s)",
            event_id,
            event_type,
            type(error).__name__,
        )
        status_code = 502 if isinstance(error, stripe.StripeError) else 500
        raise HTTPException(status_code=status_code, detail="Stripe subscription update could not be processed") from error

    return {"received": True}
