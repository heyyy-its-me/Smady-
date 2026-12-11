import asyncio
import ipaddress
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
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from auth import customer_has_subscription_access, get_current_user, subscription_access_enabled
from database import get_db
from models import customer_subscription_webhook_events, customer_subscriptions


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


async def _subscription_row(db: AsyncSession, customer_id):
    customer_uuid = customer_id if isinstance(customer_id, uuid.UUID) else uuid.UUID(str(customer_id))
    result = await db.execute(
        select(customer_subscriptions).where(customer_subscriptions.c.customer_id == customer_uuid)
    )
    return result.first()


@router.get("/plans")
async def get_plans():
    return {
        "plans": [
            {
                "key": key,
                "label": label,
                "configured": bool(os.environ.get(PLAN_PRICE_ENV[key], "").strip()),
            }
            for key, label in PLAN_LABELS.items()
        ]
    }


@router.get("/status")
async def billing_status(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    row = await _subscription_row(db, user.get("customer_id")) if user.get("customer_id") else None
    has_access = await customer_has_subscription_access(db, user.get("customer_id"))
    return {
        "enforcement_enabled": subscription_access_enabled(),
        "has_access": has_access,
        "plan_key": row.plan_key if row else None,
        "plan_label": PLAN_LABELS.get(row.plan_key) if row else None,
        "status": row.status if row else "inactive",
        "current_period_end": row.current_period_end.isoformat() if row and row.current_period_end else None,
        "cancel_at_period_end": bool(row.cancel_at_period_end) if row else False,
        "grace_period_ends_at": row.grace_period_ends_at.isoformat() if row and row.grace_period_ends_at else None,
        "usage_limits": row.usage_limits if row else None,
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
    if not user.get("customer_id"):
        raise HTTPException(status_code=400, detail="This account is not attached to a company workspace")

    api_key = _stripe_key()
    price_id = _stripe_price_id(body.plan_key)
    frontend_url = _frontend_url()
    allowed_origins = _allowed_frontend_origins(frontend_url)
    checkout_origin = _checkout_frontend_origin(request.headers.get("origin"), frontend_url, allowed_origins)
    row = await _subscription_row(db, user["customer_id"])
    if row and row.stripe_subscription_id and row.status not in REPLACEABLE_SUBSCRIPTION_STATUSES:
        raise HTTPException(status_code=409, detail="Manage the existing company subscription in the billing portal")

    try:
        stripe_customer_id = row.stripe_customer_id if row else None
        if not stripe_customer_id:
            stripe_customer = await asyncio.to_thread(
                stripe.Customer.create,
                email=user["email"],
                name=user.get("company"),
                metadata={"customer_id": str(user["customer_id"])},
                api_key=api_key,
            )
            stripe_customer_id = stripe_customer.id

        customer_uuid = uuid.UUID(str(user["customer_id"]))
        insert_stmt = pg_insert(customer_subscriptions).values(
            customer_id=customer_uuid,
            stripe_customer_id=stripe_customer_id,
            stripe_price_id=price_id,
            plan_key=body.plan_key,
            status="incomplete",
            cancel_at_period_end=False,
            grace_period_ends_at=None,
            updated_at=datetime.now(timezone.utc),
        )
        insert_stmt = insert_stmt.on_conflict_do_update(
            index_elements=[customer_subscriptions.c.customer_id],
            set_={
                "stripe_customer_id": stripe_customer_id,
                "stripe_subscription_id": None,
                "stripe_price_id": price_id,
                "plan_key": body.plan_key,
                "status": "incomplete",
                "cancel_at_period_end": False,
                "grace_period_ends_at": None,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        await db.execute(insert_stmt)
        await db.commit()

        session = await asyncio.to_thread(
            stripe.checkout.Session.create,
            mode="subscription",
            customer=stripe_customer_id,
            client_reference_id=str(customer_uuid),
            line_items=[{"price": price_id, "quantity": 1}],
            success_url=f"{checkout_origin}/billing?success=1&session_id={{CHECKOUT_SESSION_ID}}",
            cancel_url=f"{checkout_origin}/billing?checkout=cancelled",
            metadata={"customer_id": str(customer_uuid), "plan_key": body.plan_key},
            subscription_data={"metadata": {"customer_id": str(customer_uuid), "plan_key": body.plan_key}},
            allow_promotion_codes=True,
            api_key=api_key,
        )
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
    row = await _subscription_row(db, user.get("customer_id")) if user.get("customer_id") else None
    if not row or not row.stripe_customer_id:
        raise HTTPException(status_code=404, detail="No Stripe customer is linked to this company")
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
    customer_id = _metadata_value(subscription, "customer_id")
    stripe_customer_id = _value(subscription, "customer")
    if stripe_customer_id and not isinstance(stripe_customer_id, str):
        stripe_customer_id = _value(stripe_customer_id, "id")

    metadata_uuid = None
    if customer_id:
        try:
            metadata_uuid = uuid.UUID(str(customer_id))
        except ValueError:
            raise RuntimeError("Stripe subscription has invalid workspace metadata")
    if expected_customer_id and metadata_uuid and metadata_uuid != uuid.UUID(str(expected_customer_id)):
        raise RuntimeError("Checkout Session and Stripe Subscription workspace metadata disagree")
    if expected_customer_id and not metadata_uuid:
        metadata_uuid = uuid.UUID(str(expected_customer_id))
    if expected_stripe_customer_id and stripe_customer_id != expected_stripe_customer_id:
        raise RuntimeError("Checkout Session and Stripe Subscription customers disagree")

    workspace_row = await _subscription_row(db, metadata_uuid) if metadata_uuid else None
    stripe_customer_row = None
    if stripe_customer_id:
        result = await db.execute(
            select(customer_subscriptions).where(customer_subscriptions.c.stripe_customer_id == stripe_customer_id)
        )
        stripe_customer_row = result.first()
    if workspace_row and stripe_customer_row and workspace_row.customer_id != stripe_customer_row.customer_id:
        raise RuntimeError("Stripe Customer is linked to a different workspace")
    existing = workspace_row or stripe_customer_row
    if not existing:
        raise RuntimeError("Stripe Subscription could not be associated with a workspace")
    if expected_customer_id and str(existing.customer_id) != str(expected_customer_id):
        raise RuntimeError("Stripe Subscription is associated with a different workspace")
    if stripe_customer_id and existing.stripe_customer_id and existing.stripe_customer_id != stripe_customer_id:
        raise RuntimeError("Stripe Customer does not match the workspace billing record")

    status = _value(subscription, "status", "incomplete")

    items = _value(_value(subscription, "items", {}), "data", []) or []
    first_item = items[0] if items else None
    price = _value(first_item, "price", {}) if first_item else {}
    price_id = _value(price, "id") or existing.stripe_price_id
    plan_key = _metadata_value(subscription, "plan_key") or existing.plan_key
    if plan_key not in PLAN_LABELS:
        plan_key = next((key for key, env_name in PLAN_PRICE_ENV.items() if os.environ.get(env_name) == price_id), None)

    grace_period_ends_at = None
    if status == "past_due":
        grace_period_ends_at = existing.grace_period_ends_at
        if grace_period_ends_at is None:
            grace_period_ends_at = datetime.now(timezone.utc) + timedelta(days=_grace_period_days())

    period_start = _value(subscription, "current_period_start")
    period_end = _value(subscription, "current_period_end")
    if first_item:
        period_start = period_start or _value(first_item, "current_period_start")
        period_end = period_end or _value(first_item, "current_period_end")

    updates = {
        "stripe_customer_id": stripe_customer_id or existing.stripe_customer_id,
        "stripe_subscription_id": _value(subscription, "id"),
        "stripe_price_id": price_id,
        "plan_key": plan_key,
        "status": status,
        "current_period_start": _period_datetime(period_start),
        "current_period_end": _period_datetime(period_end),
        "cancel_at_period_end": bool(_value(subscription, "cancel_at_period_end", False)),
        "grace_period_ends_at": grace_period_ends_at,
        "updated_at": datetime.now(timezone.utc),
    }
    updates["last_stripe_event_created"] = event_created
    await db.execute(
        customer_subscriptions.update()
        .where(
            customer_subscriptions.c.customer_id == existing.customer_id,
            customer_subscriptions.c.last_stripe_event_created <= event_created,
        )
        .values(**updates)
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
            pg_insert(customer_subscription_webhook_events)
            .values(event_id=event_id, event_type=event_type)
            .on_conflict_do_nothing(index_elements=[customer_subscription_webhook_events.c.event_id])
            .returning(customer_subscription_webhook_events.c.event_id)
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
            expected_customer_id = _metadata_value(event_object, "customer_id")
            if not subscription_id or not expected_customer_id:
                raise RuntimeError("Completed Checkout Session is missing subscription/workspace association")
            await _fetch_and_sync_subscription(
                db,
                subscription_id,
                event_created=event_created,
                expected_customer_id=expected_customer_id,
                expected_stripe_customer_id=session_customer_id,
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
