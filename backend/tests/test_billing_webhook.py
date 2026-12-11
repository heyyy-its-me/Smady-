"""Webhook, workspace association, persistence and subscription access regressions."""
import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy.dialects import postgresql
from starlette.requests import Request

BACKEND_DIR = Path(__file__).resolve().parents[1]
TEST_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BACKEND_DIR))
sys.path.insert(0, str(TEST_DIR))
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

import auth  # noqa: E402
from routers import billing_router  # noqa: E402
from test_billing_workspace_flow import (  # noqa: E402
    FakeDB,
    WORKSPACE_A,
    configure_webhook,
    make_event,
    request,
    subscription as workspace_subscription,
    workspace_row,
)

WEBHOOK_SECRET = "whsec_test_only_not_a_real_secret"


def subscription(status="active", *, workspace_id=WORKSPACE_A, stripe_customer_id="cus_a"):
    value = workspace_subscription(workspace_id, stripe_customer_id)
    value["status"] = status
    return value


def call_webhook(event, db, *, signature="sig"):
    return asyncio.run(billing_router.stripe_webhook(request("/api/billing/webhook"), signature, db))


def test_webhook_rejects_missing_signing_secret(monkeypatch):
    monkeypatch.delenv("STRIPE_WEBHOOK_SECRET", raising=False)
    db = FakeDB()
    with pytest.raises(HTTPException) as error:
        call_webhook({}, db)
    assert error.value.status_code == 503
    assert not db.statements


def test_webhook_rejects_missing_signature(monkeypatch):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK_SECRET)
    db = FakeDB()
    with pytest.raises(HTTPException) as error:
        call_webhook({}, db, signature=None)
    assert error.value.status_code == 400
    assert not db.statements


def test_webhook_rejects_invalid_signature_or_payload(monkeypatch):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", WEBHOOK_SECRET)

    def reject_signature(*_args):
        raise ValueError("signature mismatch")

    monkeypatch.setattr(billing_router.stripe.Webhook, "construct_event", reject_signature)
    db = FakeDB()
    with pytest.raises(HTTPException) as error:
        call_webhook({}, db)
    assert error.value.status_code == 400
    assert not db.statements


@pytest.mark.parametrize(
    ("event_type", "status"),
    [
        ("customer.subscription.created", "active"),
        ("customer.subscription.updated", "trialing"),
        ("customer.subscription.deleted", "canceled"),
    ],
)
def test_subscription_events_update_the_matching_workspace(monkeypatch, event_type, status):
    event = make_event(event_type, subscription(status), event_id=f"evt_{status}")
    retrieved = configure_webhook(monkeypatch, event, subscription(status))
    row = workspace_row()
    db = FakeDB(rows=[row, row])

    result = call_webhook(event, db)

    update = next(statement for statement in db.statements if getattr(statement, "is_update", False))
    compiled = update.compile(dialect=postgresql.dialect())
    assert result == {"received": True}
    assert compiled.params["status"] == status
    assert any(value == WORKSPACE_A for value in compiled.params.values())
    assert not retrieved
    assert db.commits == 1


@pytest.mark.parametrize(
    ("event_type", "status"),
    [("invoice.payment_failed", "past_due"), ("invoice.payment_succeeded", "active")],
)
def test_invoice_payment_events_retrieve_and_sync_the_subscription(monkeypatch, event_type, status):
    event = make_event(event_type, {"subscription": "sub_a"}, event_id=f"evt_{event_type}")
    retrieved = configure_webhook(monkeypatch, event, subscription(status))
    row = workspace_row()
    db = FakeDB(rows=[row, row])

    result = call_webhook(event, db)

    update = next(statement for statement in db.statements if getattr(statement, "is_update", False))
    assert result == {"received": True}
    assert retrieved == ["sub_a"]
    assert update.compile(dialect=postgresql.dialect()).params["status"] == status
    assert db.commits == 1


def test_checkout_completed_retrieves_subscription_and_checks_session_workspace(monkeypatch):
    event = make_event(
        "checkout.session.completed",
        {
            "subscription": "sub_a",
            "customer": "cus_a",
            "metadata": {"customer_id": str(WORKSPACE_A)},
        },
    )
    retrieved = configure_webhook(monkeypatch, event, subscription())
    row = workspace_row()
    db = FakeDB(rows=[row, row])

    result = call_webhook(event, db)

    update = next(statement for statement in db.statements if getattr(statement, "is_update", False))
    values = update.compile(dialect=postgresql.dialect()).params
    assert result == {"received": True}
    assert retrieved == ["sub_a"]
    assert values["stripe_subscription_id"] == "sub_a"
    assert values["stripe_customer_id"] == "cus_a"
    assert values["status"] == "active"
    assert db.commits == 1


@pytest.mark.parametrize("event_type", ["invoice.paid", "invoice.payment_action_required", "invoice.created"])
def test_unconfigured_invoice_events_are_acknowledged_without_mutating_billing_state(monkeypatch, event_type):
    event = make_event(event_type, {"subscription": "sub_a"})
    retrieved = configure_webhook(monkeypatch, event, subscription())
    db = FakeDB()

    result = call_webhook(event, db)

    assert result == {"received": True}
    assert not retrieved
    assert not db.statements
    assert db.commits == 0


def test_unmatched_subscription_event_returns_retryable_error(monkeypatch):
    event = make_event("customer.subscription.created", subscription())
    configure_webhook(monkeypatch, event, subscription())
    db = FakeDB(rows=[None, None])

    with pytest.raises(HTTPException) as error:
        call_webhook(event, db)

    assert error.value.status_code == 500
    assert db.commits == 0
    assert db.rollbacks == 1
    assert not any(getattr(statement, "is_update", False) for statement in db.statements)


def test_duplicate_event_is_acknowledged_without_reprocessing(monkeypatch):
    event = make_event("customer.subscription.updated", subscription())
    retrieved = configure_webhook(monkeypatch, event, subscription())
    db = FakeDB(event_id=None)

    result = call_webhook(event, db)

    assert result == {"received": True, "duplicate": True}
    assert not retrieved
    assert len(db.statements) == 1
    assert db.commits == 0
    assert db.rollbacks == 1


class FailingDB(FakeDB):
    def __init__(self, *, fail_execute_at=None, fail_commit=False, **kwargs):
        super().__init__(**kwargs)
        self.fail_execute_at = fail_execute_at
        self.fail_commit = fail_commit

    async def execute(self, statement):
        if self.fail_execute_at == len(self.statements) + 1:
            self.statements.append(statement)
            raise RuntimeError("simulated database failure")
        return await super().execute(statement)

    async def commit(self):
        if self.fail_commit:
            raise RuntimeError("simulated commit failure")
        await super().commit()


@pytest.mark.parametrize(("fail_at", "fail_commit"), [(1, False), (4, False), (None, True)])
def test_database_failures_remain_retryable(monkeypatch, fail_at, fail_commit):
    event = make_event("customer.subscription.created", subscription())
    configure_webhook(monkeypatch, event, subscription())
    row = workspace_row()
    db = FailingDB(rows=[row, row], fail_execute_at=fail_at, fail_commit=fail_commit)

    with pytest.raises(HTTPException) as error:
        call_webhook(event, db)

    assert error.value.status_code == 500
    assert db.commits == 0
    assert db.rollbacks == 1


def test_stripe_retrieval_failure_returns_retryable_response(monkeypatch):
    event = make_event("checkout.session.completed", {
        "subscription": "sub_a",
        "customer": "cus_a",
        "metadata": {"customer_id": str(WORKSPACE_A)},
    })
    configure_webhook(monkeypatch, event, subscription())

    def fail_retrieve(*_args, **_kwargs):
        raise billing_router.stripe.StripeError("simulated API failure")

    monkeypatch.setattr(billing_router.stripe.Subscription, "retrieve", fail_retrieve)
    db = FakeDB()

    with pytest.raises(HTTPException) as error:
        call_webhook(event, db)

    assert error.value.status_code == 502
    assert db.commits == 0
    assert db.rollbacks == 1


def test_older_event_update_is_guarded_by_persisted_event_timestamp(monkeypatch):
    event = make_event("customer.subscription.updated", subscription(), created=100)
    configure_webhook(monkeypatch, event, subscription())
    row = workspace_row(last_event=200)
    db = FakeDB(rows=[row, row])

    result = call_webhook(event, db)

    update = next(statement for statement in db.statements if getattr(statement, "is_update", False))
    compiled = update.compile(dialect=postgresql.dialect())
    assert result == {"received": True}
    assert "last_stripe_event_created <=" in str(compiled)
    assert compiled.params["last_stripe_event_created_1"] == 100
    assert db.commits == 1


@pytest.mark.parametrize(
    ("status", "period_end_future", "grace_future", "expected"),
    [
        ("active", True, False, True),
        ("trialing", True, False, True),
        ("active", False, False, False),
        ("past_due", False, True, True),
        ("past_due", False, False, False),
        ("canceled", True, False, False),
    ],
)
def test_current_subscription_entitlement_rules(status, period_end_future, grace_future, expected):
    now = datetime.now(timezone.utc)
    row = type("SubscriptionState", (), {
        "status": status,
        "current_period_end": now + timedelta(days=1) if period_end_future else now - timedelta(days=1),
        "grace_period_ends_at": now + timedelta(days=1) if grace_future else None,
    })()
    assert auth._subscription_is_entitled(row, now=now) is expected
