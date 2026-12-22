import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi import HTTPException
from starlette.requests import Request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for key, value in {"DB_HOST": "localhost", "DB_PORT": "5432", "DB_USER": "test", "DB_PASSWORD": "test", "PG_DATABASE": "test", "DB_SCHEMA": "smady", "JWT_SECRET": "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"}.items():
    os.environ.setdefault(key, value)
from routers import billing_router  # noqa: E402

USER_A = UUID("f488073d-bb6e-4cf6-9080-0fdfb5d1c1bb")
USER_B = UUID("a8a70e36-44c9-45d9-9360-c475d6c64fa3")


class Result:
    def __init__(self, row=None, value=None):
        self.row, self.value = row, value

    def first(self):
        return self.row

    def scalar(self):
        return self.value

    def scalar_one_or_none(self):
        return self.value


class FakeDB:
    def __init__(self, results=()):
        self.results = list(results)
        self.statements = []
        self.commits = 0
        self.rollbacks = 0

    async def execute(self, statement):
        self.statements.append(statement)
        return self.results.pop(0) if self.results else Result()

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        self.rollbacks += 1


def request(origin="https://smadyai.com"):
    headers = [] if origin is None else [(b"origin", origin.encode())]
    return Request({"type": "http", "method": "POST", "path": "/api/billing/checkout", "headers": headers})


def configure_checkout(monkeypatch, plan="monthly", *, prior_subscription=None, customer=None):
    price_ids = {"monthly": "price_m", "six-month": "price_6m", "yearly": "price_y"}
    price_id = price_ids[plan]
    env_key = billing_router.PLAN_PRICE_ENV[plan]
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_mock")
    monkeypatch.setenv("PUBLIC_FRONTEND_URL", "https://smadyai.com")
    monkeypatch.setenv("ALLOWED_FRONTEND_ORIGINS", "https://smadyai.com")
    monkeypatch.setenv(env_key, price_id)
    monkeypatch.setenv("BILLING_USAGE_LIMITS_JSON", json.dumps({
        "monthly": {"leads": 100, "emails": 100},
        "six-month": {"leads": 500, "emails": 500},
        "yearly": {"leads": 1000, "emails": 1000},
    }))
    expected = billing_router.PLAN_PRICES[plan]
    monkeypatch.setattr(billing_router.stripe.Price, "retrieve", lambda *_a, **_k: {
        "active": True, "currency": "usd", "unit_amount": expected[0],
        "recurring": {"interval": expected[1], "interval_count": expected[2]},
    })
    customer_calls, checkout_calls = [], []
    monkeypatch.setattr(billing_router.stripe.Customer, "create", lambda **kw: (customer_calls.append(kw) or SimpleNamespace(id="cus_user_a")))
    monkeypatch.setattr(billing_router.stripe.checkout.Session, "create", lambda **kw: (checkout_calls.append(kw) or SimpleNamespace(id="cs_trial", url="https://checkout.stripe.com/test", expires_at=2_000_000_000)))
    results = [Result(), Result(row=prior_subscription), Result(row=customer)]
    if not customer:
        results.append(Result())
    results.append(Result(row=prior_subscription))
    return FakeDB(results), customer_calls, checkout_calls


@pytest.mark.parametrize(("plan", "price_id", "amount", "interval", "count"), [
    ("monthly", "price_m", 1990, "month", 1),
    ("six-month", "price_6m", 9990, "month", 6),
    ("yearly", "price_y", 14999, "year", 1),
])
def test_checkout_uses_user_owned_plan_price_and_one_time_trial(monkeypatch, plan, price_id, amount, interval, count):
    db, customer_calls, checkout_calls = configure_checkout(monkeypatch, plan)
    result = asyncio.run(billing_router.create_checkout_session(
        billing_router.CheckoutRequest(plan_key=plan), request(),
        {"id": str(USER_A), "email": "person@example.test", "full_name": "Person", "customer_id": str(USER_B)}, db,
    ))
    assert result["url"].startswith("https://checkout.stripe.com/")
    assert customer_calls[0]["metadata"] == {"user_id": str(USER_A)}
    params = checkout_calls[0]
    assert params["line_items"] == [{"price": price_id, "quantity": 1}]
    assert params["metadata"] == {"user_id": str(USER_A), "plan_key": plan, "trial_offer": "true"}
    assert params["subscription_data"]["trial_period_days"] == 30
    assert params["subscription_data"]["metadata"]["user_id"] == str(USER_A)
    trial_update = next(statement for statement in db.statements if getattr(statement, "is_update", False))
    assert trial_update.compile().params["trial_checkout_session_id"] == "cs_trial"
    assert "trial_consumed" not in trial_update.compile().params
    assert (amount, interval, count) == billing_router.PLAN_PRICES[plan]


def test_checkout_does_not_repeat_free_trial_for_prior_user_subscription(monkeypatch):
    prior = SimpleNamespace(stripe_subscription_id="sub_old", status="canceled")
    db, _customer_calls, checkout_calls = configure_checkout(monkeypatch, prior_subscription=prior, customer=SimpleNamespace(stripe_customer_id="cus_user_a"))
    asyncio.run(billing_router.create_checkout_session(
        billing_router.CheckoutRequest(plan_key="monthly"), request(),
        {"id": str(USER_A), "email": "person@example.test"}, db,
    ))
    assert "trial_period_days" not in checkout_calls[0]["subscription_data"]


def test_checkout_does_not_repeat_trial_while_first_subscription_webhook_is_pending(monkeypatch):
    customer = SimpleNamespace(stripe_customer_id="cus_user_a", trial_consumed=True)
    db, _customer_calls, checkout_calls = configure_checkout(monkeypatch, customer=customer)
    asyncio.run(billing_router.create_checkout_session(
        billing_router.CheckoutRequest(plan_key="monthly"), request(),
        {"id": str(USER_A), "email": "person@example.test"}, db,
    ))
    assert "trial_period_days" not in checkout_calls[0]["subscription_data"]


def test_open_trial_checkout_is_reused_instead_of_creating_another_trial(monkeypatch):
    from datetime import datetime, timedelta, timezone

    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_mock")
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("PUBLIC_FRONTEND_URL", "https://smadyai.com")
    monkeypatch.setenv("ALLOWED_FRONTEND_ORIGINS", "https://smadyai.com")
    monkeypatch.setenv("STRIPE_PRICE_MONTHLY", "price_m")
    monkeypatch.setenv("BILLING_USAGE_LIMITS_JSON", json.dumps({"monthly": {"leads": 100, "emails": 100}}))
    monkeypatch.setattr(billing_router.stripe.Price, "retrieve", lambda *_a, **_k: {
        "active": True, "currency": "usd", "unit_amount": 1990,
        "recurring": {"interval": "month", "interval_count": 1},
    })
    customer = SimpleNamespace(
        stripe_customer_id="cus_user_a", trial_consumed=False,
        trial_checkout_session_id="cs_existing", trial_claimed_plan_key="monthly",
        trial_claimed_until=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    monkeypatch.setattr(billing_router.stripe.checkout.Session, "retrieve", lambda *_a, **_k: {
        "status": "open", "url": "https://checkout.stripe.com/existing",
    })
    db = FakeDB([Result(), Result(), Result(row=customer)])
    result = asyncio.run(billing_router.create_checkout_session(
        billing_router.CheckoutRequest(plan_key="monthly"), request(),
        {"id": str(USER_A), "email": "person@example.test"}, db,
    ))
    assert result["url"] == "https://checkout.stripe.com/existing"
    assert db.commits == 0


def test_checkout_rejects_stripe_price_that_differs_from_public_price(monkeypatch):
    db, _customers, checkout_calls = configure_checkout(monkeypatch)
    monkeypatch.setattr(billing_router.stripe.Price, "retrieve", lambda *_a, **_k: {
        "active": True, "currency": "usd", "unit_amount": 100,
        "recurring": {"interval": "month", "interval_count": 1},
    })
    with pytest.raises(HTTPException) as error:
        asyncio.run(billing_router.create_checkout_session(
            billing_router.CheckoutRequest(plan_key="monthly"), request(),
            {"id": str(USER_A), "email": "person@example.test"}, db,
        ))
    assert error.value.status_code == 503
    assert not checkout_calls


def test_checkout_is_blocked_until_usage_entitlements_are_configured(monkeypatch):
    db, _customers, checkout_calls = configure_checkout(monkeypatch)
    monkeypatch.delenv("BILLING_USAGE_LIMITS_JSON")
    with pytest.raises(HTTPException) as error:
        asyncio.run(billing_router.create_checkout_session(
            billing_router.CheckoutRequest(plan_key="monthly"), request(),
            {"id": str(USER_A), "email": "person@example.test"}, db,
        ))
    assert error.value.status_code == 503
    assert not checkout_calls


@pytest.mark.parametrize("metric", ["leads", "emails"])
def test_usage_limit_rejects_api_requests_over_the_user_period_allowance(monkeypatch, metric):
    from datetime import datetime, timedelta, timezone

    monkeypatch.setenv("BILLING_ENFORCEMENT_ENABLED", "true")
    start = datetime.now(timezone.utc) - timedelta(days=5)
    row = SimpleNamespace(
        user_id=USER_A, status="active", current_period_start=start, current_period_end=start + timedelta(days=30),
        created_at=start, grace_period_ends_at=None, usage_limits={"leads": 100, "emails": 100}, plan_key="monthly",
    )
    db = FakeDB([Result(), Result(row=row), Result(value=98)])
    with pytest.raises(HTTPException) as error:
        asyncio.run(billing_router.enforce_usage_limit(db, USER_A, metric, 3))
    assert error.value.status_code == 402
    assert error.value.detail["code"] == "usage_limit_exceeded"
    assert error.value.detail["metric"] == metric
    assert db.statements[1].compile().params["user_id_1"] == USER_A
