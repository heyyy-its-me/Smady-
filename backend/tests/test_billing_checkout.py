"""Focused tests for Checkout plan selection and Stripe trial configuration."""
import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import HTTPException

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
from routers.google_router import _safe_auth_return_to  # noqa: E402


USER_ID = "f488073d-bb6e-4cf6-9080-0fdfb5d1c1bb"


class Result:
    def __init__(self, value=None):
        self.value = value

    def scalar_one_or_none(self):
        return self.value


class FakeDB:
    def __init__(self, prior_subscription=None):
        self.values = [prior_subscription, None, None]
        self.calls = 0

    async def execute(self, _statement):
        value = self.values[self.calls] if self.calls < len(self.values) else None
        self.calls += 1
        return Result(value)

    async def commit(self):
        pass


class FakeStripe:
    def __init__(self, amount, interval, interval_count):
        self.Price = SimpleNamespace(retrieve=lambda _price_id: {
            "active": True,
            "currency": "usd",
            "unit_amount": amount,
            "recurring": {"interval": interval, "interval_count": interval_count},
        })
        self.Customer = SimpleNamespace(create=lambda **_kwargs: SimpleNamespace(id="cus_test"))
        self.checkout = SimpleNamespace(Session=SimpleNamespace(create=self.create_session))
        self.session_params = None

    def create_session(self, **kwargs):
        self.session_params = kwargs
        return SimpleNamespace(url="https://checkout.stripe.com/c/pay/test")


@pytest.mark.parametrize(
    "plan_id,amount,interval,count,env_name",
    [
        ("monthly", 1990, "month", 1, "STRIPE_PRICE_ID_MONTHLY"),
        ("six-month", 9990, "month", 6, "STRIPE_PRICE_ID_SIX_MONTH"),
        ("yearly", 14999, "year", 1, "STRIPE_PRICE_ID_YEARLY"),
    ],
)
def test_new_user_checkout_maps_selected_plan_and_sets_30_day_trial(
    monkeypatch, plan_id, amount, interval, count, env_name
):
    price_id = f"price_{plan_id.replace('-', '_')}"
    monkeypatch.setenv(env_name, price_id)
    monkeypatch.setenv("PUBLIC_FRONTEND_URL", "https://smadyai.com")
    stripe_client = FakeStripe(amount, interval, count)
    monkeypatch.setattr(billing_router, "stripe_client", lambda: stripe_client)

    response = asyncio.run(billing_router.create_checkout_session(
        billing_router.CheckoutRequest(plan_id=plan_id),
        {"id": USER_ID, "email": "new@example.test", "name": "New User", "legacy_access": False},
        FakeDB(),
    ))

    assert response["checkout_url"].startswith("https://checkout.stripe.com/")
    assert stripe_client.session_params["line_items"] == [{"price": price_id, "quantity": 1}]
    assert stripe_client.session_params["subscription_data"]["trial_period_days"] == 30
    assert stripe_client.session_params["metadata"]["plan_id"] == plan_id


@pytest.mark.parametrize("legacy,history", [(True, None), (False, "sub_existing")])
def test_checkout_does_not_grant_new_trial_to_legacy_or_existing_subscriber(monkeypatch, legacy, history):
    monkeypatch.setenv("STRIPE_PRICE_ID_MONTHLY", "price_monthly")
    monkeypatch.setenv("PUBLIC_FRONTEND_URL", "https://smadyai.com")
    stripe_client = FakeStripe(1990, "month", 1)
    monkeypatch.setattr(billing_router, "stripe_client", lambda: stripe_client)

    asyncio.run(billing_router.create_checkout_session(
        billing_router.CheckoutRequest(plan_id="monthly"),
        {"id": USER_ID, "email": "user@example.test", "name": "User", "legacy_access": legacy},
        FakeDB(prior_subscription=history),
    ))

    assert "trial_period_days" not in stripe_client.session_params["subscription_data"]


def test_configured_price_must_match_approved_amount_and_interval():
    stripe_client = FakeStripe(1999, "month", 1)
    with pytest.raises(HTTPException) as error:
        billing_router._validate_stripe_price(stripe_client, "monthly", "price_wrong")
    assert error.value.status_code == 503


@pytest.mark.parametrize(
    "value,expected",
    [
        ("/login?plan=monthly", "/login?plan=monthly"),
        ("/signup?plan=six-month", "/signup?plan=six-month"),
        ("/login?plan=unexpected", "/login"),
        ("https://evil.example/login?plan=monthly", "/login"),
        ("/login?plan=monthly&next=https://evil.example", "/login"),
    ],
)
def test_google_oauth_return_path_keeps_only_safe_plan(value, expected):
    assert _safe_auth_return_to(value) == expected
