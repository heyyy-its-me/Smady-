import asyncio
import os
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for key, value in {"DB_HOST": "localhost", "DB_PORT": "5432", "DB_USER": "test", "DB_PASSWORD": "test", "PG_DATABASE": "test", "DB_SCHEMA": "smady", "JWT_SECRET": "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"}.items():
    os.environ.setdefault(key, value)
from routers import billing_router  # noqa: E402
from test_billing_checkout import FakeDB, Result, USER_A, USER_B  # noqa: E402

WEBHOOK_SECRET = "whsec_mock_only"


def event(event_type, obj, event_id="evt_test", created=10):
    return {"id": event_id, "type": event_type, "created": created, "data": {"object": obj}}


def subscription(status="active", *, user_id=USER_A, customer="cus_user_a", period_end=None):
    return {
        "id": "sub_user_a", "customer": customer,
        "metadata": {"user_id": str(user_id), "plan_key": "monthly"}, "status": status,
        "current_period_start": int((datetime.now(timezone.utc) - timedelta(days=1)).timestamp()),
        "current_period_end": int((period_end or datetime.now(timezone.utc) + timedelta(days=30)).timestamp()),
        "items": {"data": [{"price": {"id": "price_m"}}]},
    }


def invoke(monkeypatch, evt, db, retrieved_sub=None):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK_SECRET)
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_mock")
    monkeypatch.setenv("STRIPE_PRICE_MONTHLY", "price_m")
    monkeypatch.setenv("BILLING_USAGE_LIMITS_JSON", '{"monthly":{"leads":100,"emails":100}}')
    monkeypatch.setattr(billing_router.stripe.Webhook, "construct_event", lambda *_a: evt)
    calls = []
    monkeypatch.setattr(billing_router.stripe.Subscription, "retrieve", lambda sid, **_kw: (calls.append(sid) or retrieved_sub))
    request = SimpleNamespace(body=lambda: None)
    from starlette.requests import Request
    req = Request({"type": "http", "method": "POST", "path": "/api/billing/webhook", "headers": [], "query_string": b""})
    req.body = lambda: asyncio.sleep(0, result=b"mock")
    return asyncio.run(billing_router.stripe_webhook(req, "sig_mock", db)), calls


def user_customer():
    return SimpleNamespace(user_id=USER_A, stripe_customer_id="cus_user_a")


def test_subscription_created_activates_only_metadata_user(monkeypatch):
    evt = event("customer.subscription.created", subscription())
    db = FakeDB([Result(value="evt_test"), Result(row=user_customer()), Result(), Result()])
    response, _ = invoke(monkeypatch, evt, db)
    insert_stmt = next(statement for statement in db.statements if getattr(statement, "is_insert", False) and getattr(statement, "table", None) is billing_router.stripe_subscriptions)
    params = insert_stmt.compile(dialect=postgresql.dialect()).params
    assert response == {"received": True}
    assert params["user_id"] == USER_A
    assert params["status"] == "active"
    assert params["plan_key"] == "monthly"
    assert params["usage_limits"] == {"leads": 100, "emails": 100}
    assert db.commits == 1


def test_checkout_completed_confirms_subscription_from_stripe_before_activation(monkeypatch):
    session = {"subscription": "sub_user_a", "customer": "cus_user_a", "metadata": {"user_id": str(USER_A)}}
    evt = event("checkout.session.completed", session)
    db = FakeDB([Result(value="evt_test"), Result(row=user_customer()), Result(), Result()])
    response, retrieved = invoke(monkeypatch, evt, db, subscription())
    assert response == {"received": True}
    assert retrieved == ["sub_user_a"]
    assert any(getattr(statement, "is_insert", False) and getattr(statement, "table", None) is billing_router.stripe_subscriptions for statement in db.statements)


def test_trial_is_marked_consumed_only_after_verified_trialing_subscription(monkeypatch):
    evt = event("customer.subscription.created", subscription("trialing"))
    db = FakeDB([Result(value="evt_test"), Result(row=user_customer()), Result(), Result(), Result()])
    response, _ = invoke(monkeypatch, evt, db)
    trial_update = next(
        statement for statement in db.statements
        if getattr(statement, "is_update", False) and getattr(statement, "table", None) is billing_router.stripe_customers
    )
    assert response == {"received": True}
    assert trial_update.compile(dialect=postgresql.dialect()).params["trial_consumed"] is True


def test_expired_trial_checkout_releases_persistent_claim(monkeypatch):
    session = {"id": "cs_expired", "metadata": {"user_id": str(USER_A)}}
    evt = event("checkout.session.expired", session)
    db = FakeDB([Result(value="evt_test"), Result()])
    response, _ = invoke(monkeypatch, evt, db)
    update_stmt = next(statement for statement in db.statements if getattr(statement, "is_update", False))
    assert response == {"received": True}
    assert update_stmt.compile(dialect=postgresql.dialect()).params["trial_checkout_session_id_1"] == "cs_expired"


def test_duplicate_webhook_event_is_acknowledged_without_mutation(monkeypatch):
    evt = event("customer.subscription.created", subscription())
    db = FakeDB([Result(value=None)])
    response, _ = invoke(monkeypatch, evt, db)
    assert response == {"received": True, "duplicate": True}
    assert len(db.statements) == 1
    assert db.commits == 0


def test_failed_invoice_sets_past_due_and_revokes_access_without_grace(monkeypatch):
    monkeypatch.setenv("STRIPE_PAYMENT_GRACE_DAYS", "0")
    evt = event("invoice.payment_failed", {"subscription": "sub_user_a"})
    existing = SimpleNamespace(
        user_id=USER_A, stripe_subscription_id="sub_user_a", stripe_customer_id="cus_user_a",
        stripe_price_id="price_m", plan_key="monthly", grace_period_ends_at=None,
        last_event_created=0,
    )
    db = FakeDB([Result(value="evt_test"), Result(row=user_customer()), Result(row=existing)])
    response, _ = invoke(monkeypatch, evt, db, subscription("past_due"))
    update_stmt = next(statement for statement in db.statements if getattr(statement, "is_update", False))
    params = update_stmt.compile(dialect=postgresql.dialect()).params
    assert response == {"received": True}
    assert params["status"] == "past_due"
    assert params["grace_period_ends_at"] <= datetime.now(timezone.utc)


@pytest.mark.parametrize(("status", "end_offset", "expected"), [
    ("trialing", 1, True), ("trialing", -1, False), ("active", 1, True), ("active", -1, False),
    ("canceled", 1, False), ("incomplete", 1, False),
])
def test_trial_and_paid_entitlement_expiry(status, end_offset, expected):
    now = datetime.now(timezone.utc)
    row = SimpleNamespace(
        status=status, current_period_end=now + timedelta(days=end_offset), grace_period_ends_at=None,
        plan_key="monthly", usage_limits={"leads": 5, "emails": 5},
    )
    assert billing_router._subscription_entitled_for_usage(row) is expected


def test_subscription_cannot_be_attached_to_another_users_stripe_customer(monkeypatch):
    evt = event("customer.subscription.created", subscription(user_id=USER_B))
    db = FakeDB([Result(value="evt_test"), Result(row=user_customer())])
    with pytest.raises(HTTPException) as error:
        invoke(monkeypatch, evt, db)
    assert error.value.status_code == 500
    assert db.rollbacks == 1
