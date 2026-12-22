"""Current workspace-owned Stripe checkout and webhook regression tests."""
import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import HTTPException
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

from routers import billing_router  # noqa: E402
import server  # noqa: E402


WORKSPACE_A = UUID("f488073d-bb6e-4cf6-9080-0fdfb5d1c1bb")
WORKSPACE_B = UUID("a8a70e36-44c9-45d9-9360-c475d6c64fa3")


def test_billing_webhook_is_registered_once_and_does_not_require_user_auth():
    routes = [
        route
        for route in server.app.routes
        if getattr(route, "path", None) == "/api/billing/webhook"
        and "POST" in getattr(route, "methods", set())
    ]
    assert len(routes) == 1
    dependency_calls = {dependency.call for dependency in routes[0].dependant.dependencies}
    assert billing_router.get_current_user not in dependency_calls


class FakeResult:
    def __init__(self, row=None, scalar=None):
        self.row = row
        self.scalar = scalar

    def first(self):
        return self.row

    def scalar_one_or_none(self):
        return self.scalar


class FakeDB:
    def __init__(self, rows=(), event_id="evt_test"):
        self.rows = iter(rows)
        self.event_id = event_id
        self.statements = []
        self.commits = 0
        self.rollbacks = 0

    async def execute(self, statement):
        self.statements.append(statement)
        if getattr(statement, "is_select", False):
            return FakeResult(row=next(self.rows, None))
        if getattr(statement, "is_insert", False) and getattr(getattr(statement, "table", None), "name", None) == "customer_subscription_webhook_events":
            return FakeResult(scalar=self.event_id)
        return FakeResult()

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


def request(path, origin=None):
    headers = []
    if origin is not None:
        headers.append((b"origin", origin.encode()))
    async def receive():
        return {"type": "http.request", "body": b"{}", "more_body": False}

    return Request(
        {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "https",
            "path": path,
            "raw_path": path.encode(),
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 12345),
            "server": ("test", 443),
        },
        receive=receive,
    )


def workspace_row(workspace_id=WORKSPACE_A, stripe_customer_id="cus_a", last_event=0):
    return SimpleNamespace(
        customer_id=workspace_id,
        stripe_customer_id=stripe_customer_id,
        stripe_subscription_id=None,
        stripe_price_id="price_monthly",
        plan_key="monthly",
        status="incomplete",
        grace_period_ends_at=None,
        last_stripe_event_created=last_event,
    )


def configure_checkout(monkeypatch, *, frontend_url="https://smadyai.com"):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("PUBLIC_FRONTEND_URL", frontend_url)
    monkeypatch.setenv(
        "ALLOWED_FRONTEND_ORIGINS",
        "https://smadyai.com,https://smady.vercel.app",
    )
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_not_a_real_key")
    monkeypatch.setenv("STRIPE_PRICE_MONTHLY", "price_monthly")
    customer_calls = []

    def create_customer(**kwargs):
        customer_calls.append(kwargs)
        return SimpleNamespace(id="cus_a", metadata=kwargs["metadata"])

    monkeypatch.setattr(billing_router.stripe.Customer, "create", create_customer)
    session_calls = []
    monkeypatch.setattr(
        billing_router.stripe.checkout.Session,
        "create",
        lambda **kwargs: (session_calls.append(kwargs) or SimpleNamespace(url="https://checkout.stripe.com/session")),
    )
    return session_calls, customer_calls


@pytest.mark.parametrize("origin", ["https://smadyai.com", "https://smady.vercel.app"])
def test_checkout_keeps_authenticated_workspace_and_allowed_return_origin(monkeypatch, origin):
    calls, customers = configure_checkout(monkeypatch)
    user = {
        "id": str(UUID("a3e66d10-0a2f-4bd7-a95c-637af846b30c")),
        "customer_id": str(WORKSPACE_A),
        "email": "claude-test@example.test",
        "company": "Claude Analytics",
    }
    db = FakeDB()

    response = asyncio.run(
        billing_router.create_checkout_session(
            billing_router.CheckoutRequest(plan_key="monthly"),
            request("/api/billing/checkout", origin),
            user,
            db,
        )
    )

    assert response["url"].startswith("https://checkout.stripe.com/")
    assert len(calls) == 1
    params = calls[0]
    assert params["customer"] == "cus_a"
    assert customers[0]["metadata"]["customer_id"] == str(WORKSPACE_A)
    assert params["client_reference_id"] == str(WORKSPACE_A)
    assert params["metadata"]["customer_id"] == str(WORKSPACE_A)
    assert params["subscription_data"]["metadata"]["customer_id"] == str(WORKSPACE_A)
    assert params["success_url"].startswith(f"{origin}/billing?")
    assert params["cancel_url"] == f"{origin}/billing?checkout=cancelled"


@pytest.mark.parametrize(
    "origin",
    [
        "",
        "https://smady.example",
        "https://smadyai.com.evil.example",
        "https://smadyai.com/path",
        "https://smadyai.com?",
        "https://smadyai.com#",
        "https://user@smadyai.com",
        "https://smadyai.com:invalid",
        "https://smadyai.com:",
        "https://smadyai.com ",
        "http://smadyai.com",
        "null",
    ],
)
def test_checkout_rejects_unknown_or_malformed_production_origin(monkeypatch, origin):
    calls, _customers = configure_checkout(monkeypatch)
    with pytest.raises(HTTPException) as error:
        asyncio.run(
            billing_router.create_checkout_session(
                billing_router.CheckoutRequest(plan_key="monthly"),
                request("/api/billing/checkout", origin),
                {"customer_id": str(WORKSPACE_A), "email": "user@example.test"},
                FakeDB(),
            )
        )
    assert error.value.status_code == 409
    assert "allowed SMADY site" in error.value.detail
    assert not calls


@pytest.mark.parametrize(
    "configured",
    [
        "",
        "https://smadyai.com,",
        "https://smadyai.com/path,https://smady.vercel.app",
        "https://smadyai.com,https://user@smady.vercel.app",
        "https://smadyai.com,http://smady.vercel.app",
        "https://smady.vercel.app",
    ],
)
def test_allowed_origin_configuration_must_be_valid_and_include_canonical_domain(monkeypatch, configured):
    configure_checkout(monkeypatch)
    monkeypatch.setenv("ALLOWED_FRONTEND_ORIGINS", configured)
    with pytest.raises(HTTPException) as error:
        billing_router._allowed_frontend_origins(billing_router._frontend_url())
    assert error.value.status_code == 503


def test_checkout_without_origin_uses_the_canonical_frontend_url(monkeypatch):
    calls, _customers = configure_checkout(monkeypatch)
    asyncio.run(
        billing_router.create_checkout_session(
            billing_router.CheckoutRequest(plan_key="monthly"),
            request("/api/billing/checkout"),
            {"customer_id": str(WORKSPACE_A), "email": "user@example.test"},
            FakeDB(),
        )
    )
    assert calls[0]["success_url"].startswith("https://smadyai.com/billing?")
    assert calls[0]["cancel_url"] == "https://smadyai.com/billing?checkout=cancelled"


def test_billing_status_reads_only_the_authenticated_workspace(monkeypatch):
    row = SimpleNamespace(
        customer_id=WORKSPACE_A,
        stripe_customer_id="cus_a",
        stripe_subscription_id="sub_a",
        plan_key="monthly",
        status="active",
        current_period_end=None,
        cancel_at_period_end=False,
        grace_period_ends_at=None,
        usage_limits=None,
    )
    seen_customer_ids = []

    async def has_access(_db, customer_id):
        seen_customer_ids.append(customer_id)
        return True

    monkeypatch.setattr(billing_router, "customer_has_subscription_access", has_access)
    monkeypatch.setattr(billing_router, "subscription_access_enabled", lambda: True)
    result = asyncio.run(billing_router.billing_status({"customer_id": str(WORKSPACE_A)}, FakeDB(rows=[row])))

    assert result["status"] == "active"
    assert result["has_subscription"] is True
    assert seen_customer_ids == [str(WORKSPACE_A)]


@pytest.mark.parametrize("value", ["", "not-a-url", "https://smadyai.com/billing", "http://smadyai.com"])
def test_frontend_origin_configuration_is_rejected_when_invalid_or_insecure(monkeypatch, value):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("PUBLIC_FRONTEND_URL", value)
    with pytest.raises(HTTPException) as error:
        billing_router._frontend_url()
    assert error.value.status_code == 503


def test_checkout_reuses_only_the_stripe_customer_linked_to_the_authenticated_workspace(monkeypatch):
    calls, customers = configure_checkout(monkeypatch)
    existing = workspace_row(stripe_customer_id="cus_workspace_a")
    db = FakeDB(rows=[existing])

    asyncio.run(
        billing_router.create_checkout_session(
            billing_router.CheckoutRequest(plan_key="monthly"),
            request("/api/billing/checkout", "https://smadyai.com"),
            {"id": "user-a", "customer_id": str(WORKSPACE_A), "email": "user-a@example.test"},
            db,
        )
    )

    assert not customers
    assert calls[0]["customer"] == "cus_workspace_a"
    assert calls[0]["metadata"]["customer_id"] == str(WORKSPACE_A)


def configure_webhook(monkeypatch, event, subscription_value):
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "whsec_test_not_a_real_secret")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_not_a_real_key")
    monkeypatch.setattr(billing_router.stripe.Webhook, "construct_event", lambda *_args: event)
    retrieve_calls = []
    monkeypatch.setattr(
        billing_router.stripe.Subscription,
        "retrieve",
        lambda subscription_id, **_kwargs: (retrieve_calls.append(subscription_id) or subscription_value),
    )
    return retrieve_calls


def make_event(event_type, obj, *, event_id="evt_test", created=100):
    return {"id": event_id, "type": event_type, "created": created, "data": {"object": obj}}


def subscription(workspace_id=WORKSPACE_A, stripe_customer_id="cus_a"):
    return {
        "id": "sub_a",
        "customer": stripe_customer_id,
        "metadata": {"customer_id": str(workspace_id), "plan_key": "monthly"},
        "status": "active",
        "current_period_start": 100,
        "current_period_end": 200,
        "items": {"data": [{"price": {"id": "price_monthly"}}]},
    }


def test_checkout_webhook_updates_only_the_session_workspace(monkeypatch):
    event = make_event(
        "checkout.session.completed",
        {
            "subscription": "sub_a",
            "customer": "cus_a",
            "metadata": {"customer_id": str(WORKSPACE_A)},
        },
    )
    retrieve_calls = configure_webhook(monkeypatch, event, subscription())
    row_a = workspace_row()
    db = FakeDB(rows=[row_a, row_a])

    response = asyncio.run(billing_router.stripe_webhook(request("/api/billing/webhook"), "sig", db))

    assert response == {"received": True}
    assert retrieve_calls == ["sub_a"]
    assert db.commits == 1
    update = next(stmt for stmt in db.statements if getattr(stmt, "is_update", False))
    compiled = update.compile(dialect=postgresql.dialect())
    assert any(value == WORKSPACE_A for value in compiled.params.values())
    assert "last_stripe_event_created <=" in str(compiled)


def test_checkout_webhook_workspace_mismatch_is_retryable(monkeypatch):
    event = make_event(
        "checkout.session.completed",
        {"subscription": "sub_a", "customer": "cus_a", "metadata": {"customer_id": str(WORKSPACE_A)}},
    )
    configure_webhook(monkeypatch, event, subscription(workspace_id=WORKSPACE_B, stripe_customer_id="cus_b"))
    row_a = workspace_row()
    db = FakeDB(rows=[None, row_a])

    with pytest.raises(HTTPException) as error:
        asyncio.run(billing_router.stripe_webhook(request("/api/billing/webhook"), "sig", db))
    assert error.value.status_code == 500
    assert db.commits == 0
    assert db.rollbacks == 1
    assert not any(getattr(stmt, "is_update", False) for stmt in db.statements)


def test_unmatched_subscription_webhook_is_retryable(monkeypatch):
    event = make_event("customer.subscription.created", subscription())
    configure_webhook(monkeypatch, event, subscription())
    db = FakeDB(rows=[None, None])

    with pytest.raises(HTTPException) as error:
        asyncio.run(billing_router.stripe_webhook(request("/api/billing/webhook"), "sig", db))
    assert error.value.status_code == 500
    assert db.commits == 0
    assert db.rollbacks == 1


def test_older_subscription_event_cannot_overwrite_newer_workspace_state(monkeypatch):
    event = make_event("customer.subscription.updated", subscription(), created=100)
    configure_webhook(monkeypatch, event, subscription())
    row = workspace_row(last_event=200)
    db = FakeDB(rows=[row, row])

    response = asyncio.run(billing_router.stripe_webhook(request("/api/billing/webhook"), "sig", db))

    update = next(stmt for stmt in db.statements if getattr(stmt, "is_update", False))
    compiled = update.compile(dialect=postgresql.dialect())
    assert response == {"received": True}
    assert "last_stripe_event_created <=" in str(compiled)
    assert compiled.params["last_stripe_event_created_1"] == 100
    assert db.commits == 1


def test_duplicate_webhook_event_is_ignored_without_retrieval(monkeypatch):
    event = make_event("checkout.session.completed", {"subscription": "sub_a"})
    retrieve_calls = configure_webhook(monkeypatch, event, subscription())
    db = FakeDB(event_id=None)

    response = asyncio.run(billing_router.stripe_webhook(request("/api/billing/webhook"), "sig", db))

    assert response == {"received": True, "duplicate": True}
    assert retrieve_calls == []
    assert db.commits == 0
    assert db.rollbacks == 1
