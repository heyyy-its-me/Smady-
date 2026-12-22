"""Checkout and OAuth return-path regressions for the current implementation."""
import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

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

from routers import billing_router, google_router  # noqa: E402
from test_billing_workspace_flow import FakeDB, WORKSPACE_A, configure_checkout, request, workspace_row  # noqa: E402


@pytest.mark.parametrize(
    ("plan_key", "price_env"),
    [
        ("monthly", "STRIPE_PRICE_MONTHLY"),
        ("six-month", "STRIPE_PRICE_SIX_MONTH"),
        ("yearly", "STRIPE_PRICE_YEARLY"),
    ],
)
def test_checkout_uses_the_configured_price_for_each_plan_without_adding_a_trial(
    monkeypatch, plan_key, price_env
):
    session_calls, _customer_calls = configure_checkout(monkeypatch)
    price_id = f"price_configured_{plan_key.replace('-', '_')}"
    monkeypatch.setenv(price_env, price_id)
    user = {
        "id": "user-test-id",
        "customer_id": str(WORKSPACE_A),
        "email": "billing-test@example.test",
        "company": "Test Workspace",
    }

    result = asyncio.run(
        billing_router.create_checkout_session(
            billing_router.CheckoutRequest(plan_key=plan_key),
            request("/api/billing/checkout", "https://smadyai.com"),
            user,
            FakeDB(),
        )
    )

    assert result["url"].startswith("https://checkout.stripe.com/")
    params = session_calls[0]
    assert params["line_items"] == [{"price": price_id, "quantity": 1}]
    assert params["metadata"] == {"customer_id": str(WORKSPACE_A), "plan_key": plan_key}
    assert params["subscription_data"]["metadata"] == params["metadata"]
    # The current workspace billing implementation does not configure trials.
    assert "trial_period_days" not in params["subscription_data"]


def test_existing_active_workspace_subscription_cannot_start_another_checkout(monkeypatch):
    session_calls, customer_calls = configure_checkout(monkeypatch)
    existing = workspace_row()
    existing.stripe_subscription_id = "sub_existing"
    existing.status = "active"

    with pytest.raises(HTTPException) as error:
        asyncio.run(
            billing_router.create_checkout_session(
                billing_router.CheckoutRequest(plan_key="monthly"),
                request("/api/billing/checkout", "https://smadyai.com"),
                {"customer_id": str(WORKSPACE_A), "email": "billing-test@example.test"},
                FakeDB(rows=[existing]),
            )
        )

    assert error.value.status_code == 409
    assert not session_calls
    assert not customer_calls


def test_canceled_workspace_subscription_can_checkout_again_without_a_trial(monkeypatch):
    session_calls, customer_calls = configure_checkout(monkeypatch)
    existing = workspace_row(stripe_customer_id="cus_workspace_a")
    existing.stripe_subscription_id = "sub_canceled"
    existing.status = "canceled"

    asyncio.run(
        billing_router.create_checkout_session(
            billing_router.CheckoutRequest(plan_key="monthly"),
            request("/api/billing/checkout", "https://smadyai.com"),
            {"customer_id": str(WORKSPACE_A), "email": "billing-test@example.test"},
            FakeDB(rows=[existing]),
        )
    )

    assert not customer_calls
    assert session_calls[0]["customer"] == "cus_workspace_a"
    assert "trial_period_days" not in session_calls[0]["subscription_data"]


def test_missing_selected_price_is_a_clear_configuration_error(monkeypatch):
    monkeypatch.delenv("STRIPE_PRICE_MONTHLY", raising=False)
    with pytest.raises(HTTPException) as error:
        billing_router._stripe_price_id("monthly")
    assert error.value.status_code == 503
    assert "Monthly" in error.value.detail


@pytest.mark.parametrize(
    "value",
    ["", "not-a-url", "https://smadyai.com/billing", "http://smadyai.com"],
)
def test_checkout_frontend_origin_must_be_valid_and_https_in_production(monkeypatch, value):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("PUBLIC_FRONTEND_URL", value)
    with pytest.raises(HTTPException) as error:
        billing_router._frontend_url()
    assert error.value.status_code == 503


@pytest.mark.parametrize(
    ("return_to", "expected"),
    [
        ("/login", "/login"),
        ("/signup", "/signup"),
        ("/login?plan=monthly", "/login"),
        ("/login?next=https://evil.example", "/login"),
        ("https://evil.example/login", "/login"),
        ("//evil.example/login", "/login"),
        ("/unexpected", "/login"),
    ],
)
def test_google_oauth_state_only_preserves_safe_local_return_paths(return_to, expected):
    state = google_router._encode_state("login", "test-nonce", None, return_to)
    decoded = google_router._decode_state(state, "test-nonce")
    assert decoded["return_to"] == expected
