"""Stripe signature, user association, subscription and deduplication tests."""
import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import HTTPException
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
for key, value in {
    "DB_HOST": "localhost", "DB_PORT": "5432", "DB_USER": "test",
    "DB_PASSWORD": "test", "PG_DATABASE": "test", "DB_SCHEMA": "public",
    "JWT_SECRET": "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_",
}.items():
    os.environ.setdefault(key, value)

from routers import billing_router  # noqa: E402
from auth import _subscription_is_entitled  # noqa: E402

USER_ID = UUID("f488073d-bb6e-4cf6-9080-0fdfb5d1c1bb")
SECRET = "whsec_local_test_only"


class Result:
    def __init__(self, value=None): self.value = value
    def scalar_one_or_none(self): return self.value
    def first(self): return self.value
    def fetchall(self): return []


class FakeDB:
    def __init__(self, *, duplicate=False, existing=None, fail_commit=False):
        self.statements = []
        self.duplicate = duplicate
        self.existing = existing
        self.fail_commit = fail_commit
        self.commits = 0
        self.rollbacks = 0
    async def execute(self, statement):
        self.statements.append(statement)
        table = next(iter(statement.get_final_froms()), None) if getattr(statement, "is_select", False) else getattr(statement, "table", None)
        table_name = getattr(table, "name", None)
        if table_name == "stripe_webhook_events":
            return Result(None if self.duplicate else "evt_test")
        if table_name == "stripe_subscriptions" and getattr(statement, "is_select", False):
            return Result(self.existing)
        if table_name == "stripe_customers" and getattr(statement, "is_select", False):
            return Result(USER_ID)
        if getattr(statement, "is_insert", False) and table_name == "stripe_subscriptions":
            return Result()
        return Result()
    async def commit(self):
        self.commits += 1
        if self.fail_commit: raise RuntimeError("simulated commit failure")
    async def rollback(self): self.rollbacks += 1


def setup_webhook(monkeypatch, event, *, duplicate=False, existing=None, fail_commit=False):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", SECRET)
    monkeypatch.setattr(billing_router.stripe.Webhook, "construct_event", lambda *_args: event)
    async def receive(): return {"type": "http.request", "body": b"{}", "more_body": False}
    from starlette.requests import Request
    request = Request({"type":"http", "asgi":{"version":"3.0"}, "http_version":"1.1",
        "method":"POST", "scheme":"https", "path":"/api/stripe/webhook", "raw_path":b"/api/stripe/webhook",
        "query_string":b"", "headers":[], "client":("127.0.0.1",1), "server":("test",443)}, receive=receive)
    return request, FakeDB(duplicate=duplicate, existing=existing, fail_commit=fail_commit)


def test_webhook_missing_signature_is_rejected(monkeypatch):
    event = SimpleNamespace(id="evt_test", type="ping", created=123, data={"object": {}})
    request, db = setup_webhook(monkeypatch, event)
    with pytest.raises(HTTPException) as error:
        asyncio.run(billing_router.stripe_webhook(request, None, db))
    assert error.value.status_code == 400
    assert not db.statements


def test_webhook_rejects_signature_verification_failure(monkeypatch):
    event = SimpleNamespace(id="evt_test", type="ping", created=123, data={"object": {}})
    request, db = setup_webhook(monkeypatch, event)
    def invalid_signature(*_args): raise ValueError("invalid test signature")
    monkeypatch.setattr(billing_router.stripe.Webhook, "construct_event", invalid_signature)
    with pytest.raises(HTTPException) as error:
        asyncio.run(billing_router.stripe_webhook(request, "invalid", db))
    assert error.value.status_code == 400
    assert not db.statements


def test_subscription_event_uses_created_attribute_and_links_individual_user(monkeypatch):
    subscription = {
        "id":"sub_test", "customer":"cus_user", "metadata":{"user_id":str(USER_ID),"plan_id":"monthly"},
        "status":"trialing", "trial_start":100, "trial_end":200, "current_period_start":100,
        "current_period_end":300, "start_date":100, "items":{"data":[{"price":{"id":"price_monthly"}}]},
    }
    event = SimpleNamespace(id="evt_test", type="customer.subscription.created", created=123,
                            data=SimpleNamespace(object=subscription))
    request, db = setup_webhook(monkeypatch, event)
    response = asyncio.run(billing_router.stripe_webhook(request, "test-signature", db))
    statement = next(s for s in db.statements if getattr(getattr(s, "table", None), "name", None) == "stripe_subscriptions")
    values = statement.compile(dialect=postgresql.dialect()).params
    assert response == {"received": True}
    assert values["user_id"] == USER_ID
    assert values["stripe_subscription_id"] == "sub_test"
    assert values["stripe_customer_id"] == "cus_user"
    assert values["status"] == "trialing"
    assert values["last_event_created"] == 123
    assert values["billing_interval"] == "month"
    assert values["billing_interval_count"] == 1
    assert values["trial_end"].timestamp() == 200
    assert db.commits == 1


def test_duplicate_event_is_acknowledged_without_processing(monkeypatch):
    event = SimpleNamespace(id="evt_test", type="customer.subscription.updated", created=123,
                            data=SimpleNamespace(object={"id":"sub_test"}))
    request, db = setup_webhook(monkeypatch, event, duplicate=True)
    response = asyncio.run(billing_router.stripe_webhook(request, "test-signature", db))
    assert response == {"received": True, "duplicate": True}
    assert len(db.statements) == 1
    assert db.rollbacks == 1
    assert db.commits == 0


def test_configured_stripe_endpoint_returns_http_200_after_commit(monkeypatch):
    event = SimpleNamespace(id="evt_http", type="customer.subscription.updated", created=123,
                            data=SimpleNamespace(object={"id":"sub_test"}))
    request, db = setup_webhook(monkeypatch, event)
    app = FastAPI()
    app.include_router(billing_router.stripe_compat_router)
    async def provide_database(): yield db
    app.dependency_overrides[billing_router.get_db] = provide_database
    with TestClient(app) as client:
        response = client.post("/api/stripe/webhook", content=b"{}", headers={"Stripe-Signature":"test"})
    assert response.status_code == 200
    assert response.json() == {"received": True}
    assert db.commits == 1


def test_checkout_completion_persists_subscription_to_verified_user(monkeypatch):
    session = {"id":"cs_test", "client_reference_id":str(USER_ID), "customer":"cus_user",
               "subscription":"sub_checkout", "metadata":{"plan_id":"six-month"}}
    event = SimpleNamespace(id="evt_checkout", type="checkout.session.completed", created=456,
                            data=SimpleNamespace(object=session))
    request, db = setup_webhook(monkeypatch, event)
    assert asyncio.run(billing_router.stripe_webhook(request, "signature", db)) == {"received": True}
    statement = next(s for s in db.statements if getattr(getattr(s, "table", None), "name", None) == "stripe_subscriptions")
    values = statement.compile(dialect=postgresql.dialect()).params
    assert values["user_id"] == USER_ID
    assert values["stripe_subscription_id"] == "sub_checkout"
    assert values["stripe_customer_id"] == "cus_user"
    assert values["plan_id"] == "six-month"
    assert values["billing_interval"] == "month"
    assert values["billing_interval_count"] == 6


def test_invoice_payment_failure_marks_only_referenced_subscription_past_due(monkeypatch):
    invoice_start, invoice_end = 1_900_000_000, 1_902_592_000
    event = SimpleNamespace(id="evt_invoice", type="invoice.payment_failed", created=789,
                            data=SimpleNamespace(object={"subscription":"sub_owned", "lines":{"data":[{"period":{"start":invoice_start,"end":invoice_end}}]}}))
    request, db = setup_webhook(monkeypatch, event)
    assert asyncio.run(billing_router.stripe_webhook(request, "signature", db)) == {"received": True}
    statement = next(s for s in db.statements if getattr(getattr(s, "table", None), "name", None) == "stripe_subscriptions")
    values = statement.compile(dialect=postgresql.dialect()).params
    assert values["status"] == "past_due"
    assert values["last_event_created"] == 789
    assert values["current_period_start"].timestamp() == invoice_start
    assert values["current_period_end"].timestamp() == invoice_end
    assert "status NOT IN" in statement.compile(dialect=postgresql.dialect()).string


def test_older_subscription_event_cannot_overwrite_newer_state(monkeypatch):
    newer = SimpleNamespace(user_id=USER_ID, stripe_customer_id="cus_user", last_event_created=500,
                            grace_period_ends_at=None, stripe_price_id="price_monthly", plan_id="monthly")
    subscription = {"id":"sub_test", "customer":"cus_user", "metadata":{"user_id":str(USER_ID),"plan_id":"monthly"},
                    "status":"canceled", "items":{"data":[]}}
    event = SimpleNamespace(id="evt_old", type="customer.subscription.updated", created=400,
                            data=SimpleNamespace(object=subscription))
    request, db = setup_webhook(monkeypatch, event, existing=newer)
    asyncio.run(billing_router.stripe_webhook(request, "signature", db))
    assert not any(getattr(getattr(s, "table", None), "name", None) == "stripe_subscriptions" and
                   getattr(s, "is_insert", False) for s in db.statements)


def test_database_commit_failure_rolls_back_for_stripe_retry(monkeypatch):
    event = SimpleNamespace(id="evt_fail", type="checkout.session.expired", created=123,
                            data=SimpleNamespace(object={}))
    request, db = setup_webhook(monkeypatch, event, fail_commit=True)
    with pytest.raises(HTTPException) as error:
        asyncio.run(billing_router.stripe_webhook(request, "signature", db))
    assert error.value.status_code == 500
    assert db.rollbacks == 1


def test_subscription_access_is_based_on_individual_subscription_record():
    row = SimpleNamespace(status="trialing", current_period_end=datetime.now(timezone.utc) + timedelta(days=10),
                          grace_period_ends_at=None)
    assert _subscription_is_entitled(row) is True
    row.status = "canceled"
    assert _subscription_is_entitled(row) is False
