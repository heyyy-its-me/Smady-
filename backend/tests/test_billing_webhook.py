"""Webhook delivery, persistence, and subscription access regression tests."""
import asyncio
import hashlib
import hmac
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from starlette.requests import Request

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
for key, value in {
    "DB_HOST": "localhost",
    "DB_PORT": "5432",
    "DB_USER": "test",
    "DB_PASSWORD": "test",
    "PG_DATABASE": "test",
    "DB_SCHEMA": "public",
    "JWT_SECRET": "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_",
}.items():
    os.environ.setdefault(key, value)

from auth import build_subscription_state  # noqa: E402
from routers import billing_router  # noqa: E402


USER_ID = UUID("f488073d-bb6e-4cf6-9080-0fdfb5d1c1bb")
USER_ID_TEXT = str(USER_ID)
CUTOVER = datetime(2026, 11, 1, tzinfo=timezone.utc)
NEW_USER_CREATED_AT = CUTOVER + timedelta(days=1)
PERIOD_END = datetime.now(timezone.utc) + timedelta(days=30)
PERIOD_END_UNIX = int(PERIOD_END.timestamp())
WEBHOOK_SECRET = "whsec_test_only_not_a_real_secret"


class FakeResult:
    def __init__(self, value=None):
        self.value = value

    def scalar_one_or_none(self):
        return self.value


class FakeDatabase:
    def __init__(self, event_id="evt_test", *, duplicate=False, fail_execute_at=None, fail_commit=False):
        self.event_id = None if duplicate else event_id
        self.fail_execute_at = fail_execute_at
        self.fail_commit = fail_commit
        self.statements = []
        self.commit_calls = 0
        self.rollback_calls = 0

    async def execute(self, statement):
        self.statements.append(statement)
        if self.fail_execute_at == len(self.statements):
            raise RuntimeError("simulated PostgreSQL failure")
        if len(self.statements) == 1:
            return FakeResult(self.event_id)
        if getattr(statement, "is_select", False):
            return FakeResult(USER_ID)
        return FakeResult()

    async def commit(self):
        self.commit_calls += 1
        if self.fail_commit:
            raise RuntimeError("simulated PostgreSQL commit failure")

    async def rollback(self):
        self.rollback_calls += 1


class FakeStripe:
    def __init__(self, subscription):
        self.subscription = subscription
        self.retrieved_ids = []
        self.Subscription = SimpleNamespace(retrieve=self.retrieve_subscription)

    def retrieve_subscription(self, subscription_id):
        self.retrieved_ids.append(subscription_id)
        if isinstance(self.subscription, Exception):
            raise self.subscription
        return self.subscription


def webhook_request(body=b"{\"test\":true}"):
    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "https",
            "path": "/api/stripe/webhook",
            "raw_path": b"/api/stripe/webhook",
            "query_string": b"",
            "headers": [(b"content-type", b"application/json")],
            "client": ("127.0.0.1", 12345),
            "server": ("test", 443),
        },
        receive=receive,
    )


def subscription(status, *, plan_id="monthly", subscription_id="sub_test"):
    return {
        "id": subscription_id,
        "customer": "cus_test",
        "metadata": {"user_id": USER_ID_TEXT, "plan_id": plan_id},
        "status": status,
        "current_period_end": PERIOD_END_UNIX,
        "cancel_at_period_end": status == "active" and plan_id == "monthly-canceling",
        "cancel_at": None,
        "canceled_at": int(time.time()) if status == "canceled" else None,
        "items": {
            "data": [
                {
                    "price": {"id": f"price_{plan_id}"},
                    "current_period_end": PERIOD_END_UNIX,
                }
            ]
        },
    }


def make_event(event_type, obj, *, event_id="evt_test", created=None):
    return {
        "id": event_id,
        "type": event_type,
        "created": int(time.time()) if created is None else created,
        "data": {"object": obj},
    }


def signed_request(event, *, valid=True):
    payload = json.dumps(event, separators=(",", ":")).encode()
    timestamp = int(time.time())
    signed_payload = str(timestamp).encode() + b"." + payload
    signature = hmac.new(WEBHOOK_SECRET.encode(), signed_payload, hashlib.sha256).hexdigest()
    if not valid:
        signature = "0" * 64
    return webhook_request(payload), f"t={timestamp},v1={signature}"


def configure_verified_event(monkeypatch, event):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK_SECRET)
    monkeypatch.setattr(
        billing_router.stripe.Webhook,
        "construct_event",
        lambda payload, signature, secret: event,
    )


def subscription_insert(db):
    return next(
        statement
        for statement in db.statements
        if getattr(getattr(statement, "table", None), "name", None) == "stripe_subscriptions"
    )


def inserted_subscription_state(statement):
    values = statement.compile(dialect=postgresql.dialect()).params
    return SimpleNamespace(
        status=values["status"],
        plan_id=values["plan_id"],
        current_period_end=values["current_period_end"],
        cancel_at_period_end=values["cancel_at_period_end"],
        cancel_at=values["cancel_at"],
        canceled_at=values["canceled_at"],
    )


def test_webhook_rejects_missing_signature(monkeypatch):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK_SECRET)
    db = FakeDatabase()

    with pytest.raises(HTTPException) as error:
        asyncio.run(billing_router.stripe_webhook(webhook_request(), None, db))

    assert error.value.status_code == 400
    assert db.statements == []


def test_webhook_rejects_invalid_signature(monkeypatch):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK_SECRET)
    db = FakeDatabase()
    event_request, invalid_signature = signed_request(
        make_event("checkout.session.expired", {}), valid=False
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(billing_router.stripe_webhook(event_request, invalid_signature, db))

    assert error.value.status_code == 400
    assert db.statements == []


def test_checkout_completed_activates_the_user_subscription(monkeypatch):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK_SECRET)
    event = make_event(
        "checkout.session.completed",
        {"subscription": "sub_test", "client_reference_id": USER_ID_TEXT},
    )
    event_request, valid_signature = signed_request(event)
    client = FakeStripe(subscription("active", plan_id="yearly"))
    monkeypatch.setattr(billing_router, "stripe_client", lambda: client)
    db = FakeDatabase()

    response = asyncio.run(billing_router.stripe_webhook(event_request, valid_signature, db))

    insert_statement = subscription_insert(db)
    values = insert_statement.compile(dialect=postgresql.dialect()).params
    persisted = inserted_subscription_state(insert_statement)
    access = build_subscription_state([persisted], NEW_USER_CREATED_AT, CUTOVER)
    assert response == {"received": True}
    assert client.retrieved_ids == ["sub_test"]
    assert values["user_id"] == USER_ID
    assert values["stripe_subscription_id"] == "sub_test"
    assert values["stripe_customer_id"] == "cus_test"
    assert values["stripe_price_id"] == "price_yearly"
    assert persisted.plan_id == "yearly"
    assert access["workspace_access"] is True
    assert access["access_type"] == "paid"
    assert db.commit_calls == 1


@pytest.mark.parametrize(
    ("event_type", "status", "expected_access"),
    [
        ("customer.subscription.created", "trialing", True),
        ("customer.subscription.updated", "past_due", False),
        ("customer.subscription.deleted", "canceled", False),
    ],
)
def test_subscription_events_update_workspace_access(monkeypatch, event_type, status, expected_access):
    event = make_event(event_type, {"id": "sub_test"})
    configure_verified_event(monkeypatch, event)
    monkeypatch.setattr(billing_router, "stripe_client", lambda: FakeStripe(subscription(status)))
    db = FakeDatabase()

    asyncio.run(billing_router.stripe_webhook(webhook_request(), "valid", db))

    persisted = inserted_subscription_state(subscription_insert(db))
    access = build_subscription_state([persisted], NEW_USER_CREATED_AT, CUTOVER)
    assert persisted.status == status
    assert access["workspace_access"] is expected_access
    assert db.commit_calls == 1


@pytest.mark.parametrize(
    ("event_type", "status", "expected_access"),
    [("invoice.payment_failed", "past_due", False), ("invoice.paid", "active", True)],
)
def test_invoice_events_reconcile_subscription_access(monkeypatch, event_type, status, expected_access):
    event = make_event(event_type, {"subscription": "sub_test"})
    configure_verified_event(monkeypatch, event)
    monkeypatch.setattr(billing_router, "stripe_client", lambda: FakeStripe(subscription(status)))
    db = FakeDatabase()

    asyncio.run(billing_router.stripe_webhook(webhook_request(), "valid", db))

    persisted = inserted_subscription_state(subscription_insert(db))
    access = build_subscription_state([persisted], NEW_USER_CREATED_AT, CUTOVER)
    assert persisted.status == status
    assert access["workspace_access"] is expected_access
    assert db.commit_calls == 1


def test_payment_action_required_syncs_past_due_and_blocks_access(monkeypatch):
    event = make_event("invoice.payment_action_required", {"subscription": "sub_test"})
    configure_verified_event(monkeypatch, event)
    client = FakeStripe(subscription("past_due"))
    monkeypatch.setattr(billing_router, "stripe_client", lambda: client)
    db = FakeDatabase()

    response = asyncio.run(billing_router.stripe_webhook(webhook_request(), "valid", db))

    persisted = inserted_subscription_state(subscription_insert(db))
    access = build_subscription_state([persisted], NEW_USER_CREATED_AT, CUTOVER)
    assert response == {"received": True}
    assert client.retrieved_ids == ["sub_test"]
    assert persisted.status == "past_due"
    assert access["workspace_access"] is False
    assert db.commit_calls == 1


def test_payment_action_required_without_subscription_reference_is_acknowledged(monkeypatch):
    event = make_event("invoice.payment_action_required", {"subscription": None})
    configure_verified_event(monkeypatch, event)
    client = FakeStripe(subscription("past_due"))
    monkeypatch.setattr(billing_router, "stripe_client", lambda: client)
    db = FakeDatabase()

    response = asyncio.run(billing_router.stripe_webhook(webhook_request(), "valid", db))

    assert response == {"received": True}
    assert client.retrieved_ids == []
    assert len(db.statements) == 1
    assert db.commit_calls == 1


def test_payment_action_required_stripe_retrieval_failure_is_retryable(monkeypatch):
    class SimulatedStripeError(billing_router.stripe.error.StripeError):
        pass

    event = make_event("invoice.payment_action_required", {"subscription": "sub_test"})
    configure_verified_event(monkeypatch, event)
    monkeypatch.setattr(
        billing_router,
        "stripe_client",
        lambda: FakeStripe(SimulatedStripeError("simulated Stripe API failure")),
    )
    db = FakeDatabase()

    with pytest.raises(HTTPException) as error:
        asyncio.run(billing_router.stripe_webhook(webhook_request(), "valid", db))

    assert error.value.status_code == 500
    assert db.rollback_calls == 1
    assert db.commit_calls == 0


def test_duplicate_webhook_event_does_not_retrieve_or_update_subscription(monkeypatch):
    event = make_event("customer.subscription.updated", {"id": "sub_test"})
    configure_verified_event(monkeypatch, event)
    client = FakeStripe(subscription("active"))
    monkeypatch.setattr(billing_router, "stripe_client", lambda: client)
    db = FakeDatabase(duplicate=True)

    response = asyncio.run(billing_router.stripe_webhook(webhook_request(), "valid", db))

    assert response == {"received": True, "duplicate": True}
    assert len(db.statements) == 1
    assert client.retrieved_ids == []
    assert db.commit_calls == 0
    assert db.rollback_calls == 1


@pytest.mark.parametrize("failure", ["event_insert", "subscription_upsert", "commit"])
def test_database_failure_returns_500_for_stripe_retry(monkeypatch, failure):
    event = make_event("invoice.payment_action_required", {"subscription": "sub_test"})
    configure_verified_event(monkeypatch, event)
    monkeypatch.setattr(billing_router, "stripe_client", lambda: FakeStripe(subscription("active")))
    failed_statement = {"event_insert": 1, "subscription_upsert": 3}.get(failure)
    db = FakeDatabase(fail_execute_at=failed_statement, fail_commit=failure == "commit")
    app = FastAPI()
    app.include_router(billing_router.webhook_router)

    async def provide_database():
        yield db

    app.dependency_overrides[billing_router.get_db] = provide_database
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(
            "/api/stripe/webhook",
            content=b"{\"test\":true}",
            headers={"Stripe-Signature": "valid", "Content-Type": "application/json"},
        )

    assert response.status_code == 500


def test_older_event_upsert_has_database_timestamp_guard(monkeypatch):
    old_event_created = 100
    event = subscription("past_due")
    db = FakeDatabase()

    asyncio.run(billing_router._upsert_subscription(db, event, old_event_created))

    statement = subscription_insert(db)
    compiled = statement.compile(dialect=postgresql.dialect())
    assert "last_event_created <=" in str(compiled)
    assert compiled.params["last_event_created"] == old_event_created
    assert compiled.params["last_event_created_1"] == old_event_created
