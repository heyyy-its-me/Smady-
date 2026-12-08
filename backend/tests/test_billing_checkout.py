"""Individual-user checkout plan and authentication regression tests."""
import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
for key, value in {
    "DB_HOST": "localhost", "DB_PORT": "5432", "DB_USER": "test",
    "DB_PASSWORD": "test", "PG_DATABASE": "test", "DB_SCHEMA": "public",
    "JWT_SECRET": "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_",
}.items():
    os.environ.setdefault(key, value)

from routers import billing_router  # noqa: E402
from routers.google_router import _safe_auth_return_to  # noqa: E402

USER_ID = UUID("f488073d-bb6e-4cf6-9080-0fdfb5d1c1bb")


class Result:
    def __init__(self, value=None): self.value = value
    def scalar_one_or_none(self): return self.value
    def scalar_one(self): return self.value
    def first(self): return self.value


class FakeDB:
    def __init__(self, user_id=USER_ID, customer_id="cus_user"):
        self.select_values = [user_id, None, None, None, None, customer_id]
        self.statements = []
        self.commits = 0
    async def execute(self, statement):
        self.statements.append(statement)
        if getattr(statement, "is_select", False):
            return Result(self.select_values.pop(0) if self.select_values else None)
        return Result("intent")
    async def flush(self): pass
    async def commit(self): self.commits += 1
    async def rollback(self): pass


@pytest.mark.parametrize(
    "plan,amount,interval,count,env",
    [("monthly",1990,"month",1,"STRIPE_PRICE_MONTHLY"),
     ("six-month",9990,"month",6,"STRIPE_PRICE_SIX_MONTH"),
     ("yearly",14999,"year",1,"STRIPE_PRICE_YEARLY")],
)
def test_checkout_uses_authenticated_user_and_selected_plan(monkeypatch, plan, amount, interval, count, env):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_dummy")
    monkeypatch.setenv(env, f"price_{plan}")
    monkeypatch.setenv("PUBLIC_FRONTEND_URL", "https://smadyai.com")
    price = {"active": True, "currency": "usd", "unit_amount": amount,
             "recurring": {"interval": interval, "interval_count": count}}
    called = {}
    monkeypatch.setattr(billing_router.stripe.Price, "retrieve", lambda *_a, **_k: price)
    customer_calls = []
    def create_customer(**kwargs):
        customer_calls.append(kwargs)
        return SimpleNamespace(id="cus_user")
    monkeypatch.setattr(billing_router.stripe.Customer, "create", create_customer)
    def create_session(**kwargs):
        called.update(kwargs)
        return SimpleNamespace(id="cs_test", url="https://checkout.stripe.com/c/pay/test")
    monkeypatch.setattr(billing_router.stripe.checkout.Session, "create", create_session)
    db = FakeDB()

    response = asyncio.run(billing_router.create_checkout_session(
        billing_router.CheckoutRequest(plan_key=plan),
        {"id": str(USER_ID), "email": "user@example.test", "name": "User"}, db,
    ))

    assert response["url"].startswith("https://checkout.stripe.com/")
    assert called["client_reference_id"] == str(USER_ID)
    assert called["line_items"] == [{"price": f"price_{plan}", "quantity": 1}]
    assert called["subscription_data"]["trial_period_days"] == 30
    assert called["metadata"] == {"user_id": str(USER_ID), "plan_id": plan}
    assert customer_calls[0]["idempotency_key"] == f"smady-customer-{USER_ID}"
    assert called["idempotency_key"].startswith("smady-checkout-")
    intent_insert = next(s for s in db.statements if getattr(getattr(s, "table", None), "name", None) == "stripe_checkout_sessions" and getattr(s, "is_insert", False))
    intent_values = intent_insert.compile().params
    assert intent_values["user_id"] == USER_ID
    assert intent_values["plan_id"] == plan


def test_checkout_session_endpoint_requires_authentication():
    app = FastAPI()
    app.include_router(billing_router.router)
    async def no_database():
        yield FakeDB()
    app.dependency_overrides[billing_router.get_db] = no_database
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post("/api/billing/checkout", json={"plan_key": "monthly"})
    assert response.status_code == 401


def test_two_users_in_one_company_create_independent_customers_and_checkouts(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_dummy")
    monkeypatch.setenv("STRIPE_PRICE_MONTHLY", "price_monthly")
    monkeypatch.setenv("PUBLIC_FRONTEND_URL", "https://smadyai.com")
    monkeypatch.setattr(billing_router.stripe.Price, "retrieve", lambda *_a, **_k: {
        "active": True, "currency": "usd", "unit_amount": 1990,
        "recurring": {"interval": "month", "interval_count": 1},
    })
    customer_calls, session_calls = [], []
    def create_customer(**kwargs):
        customer_calls.append(kwargs)
        return SimpleNamespace(id=f"cus_{kwargs['metadata']['user_id']}")
    def create_session(**kwargs):
        session_calls.append(kwargs)
        return SimpleNamespace(id=f"cs_{len(session_calls)}", url="https://checkout.stripe.com/c/pay/test")
    monkeypatch.setattr(billing_router.stripe.Customer, "create", create_customer)
    monkeypatch.setattr(billing_router.stripe.checkout.Session, "create", create_session)
    company_id = UUID("00000000-0000-0000-0000-000000000099")
    user_ids = [USER_ID, UUID("f488073d-bb6e-4cf6-9080-0fdfb5d1c1bc")]
    databases = [FakeDB(user_id, f"cus_{user_id}") for user_id in user_ids]

    for index, user_id in enumerate(user_ids):
        asyncio.run(billing_router.create_checkout_session(
            billing_router.CheckoutRequest(plan_key="monthly"),
            {"id": str(user_id), "customer_id": str(company_id), "email": f"u{index}@example.test", "name": "User"},
            databases[index],
        ))

    assert {call["metadata"]["user_id"] for call in customer_calls} == {str(uid) for uid in user_ids}
    assert {call["client_reference_id"] for call in session_calls} == {str(uid) for uid in user_ids}


def test_configured_stripe_price_must_match_approved_plan():
    with pytest.raises(Exception):
        billing_router._validate_stripe_price(
            {"active": True, "currency": "usd", "unit_amount": 1999,
             "recurring": {"interval": "month", "interval_count": 1}}, "monthly"
        )


@pytest.mark.parametrize("value,expected", [
    ("/login?plan=monthly", "/login?plan=monthly"),
    ("/signup?plan=six-month", "/signup?plan=six-month"),
    ("/login?plan=bad", "/login"),
    ("https://evil.example/login?plan=monthly", "/login"),
])
def test_google_oauth_return_path_preserves_only_safe_plan(value, expected):
    assert _safe_auth_return_to(value) == expected
