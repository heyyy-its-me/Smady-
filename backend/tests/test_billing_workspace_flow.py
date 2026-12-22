"""Billing ownership regressions: subscription state belongs to an individual user."""
import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from sqlalchemy.dialects import postgresql

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
for key, value in {"DB_HOST": "localhost", "DB_PORT": "5432", "DB_USER": "test", "DB_PASSWORD": "test", "PG_DATABASE": "test", "DB_SCHEMA": "smady", "JWT_SECRET": "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"}.items():
    os.environ.setdefault(key, value)
import auth  # noqa: E402
from models import stripe_subscriptions  # noqa: E402
from routers import billing_router  # noqa: E402
from routers import leads_router  # noqa: E402
from test_billing_checkout import FakeDB, Result  # noqa: E402

USER_ID = UUID("f488073d-bb6e-4cf6-9080-0fdfb5d1c1bb")


def test_billing_webhook_is_registered_once_without_browser_auth_dependency():
    routes = [route for route in billing_router.router.routes if route.path == "/api/billing/webhook" and "POST" in route.methods]
    assert len(routes) == 1
    assert all(parameter.name != "user" for parameter in routes[0].dependant.query_params)


def test_subscription_access_query_is_scoped_to_user_id(monkeypatch):
    monkeypatch.setenv("BILLING_ENFORCEMENT_ENABLED", "true")
    row = SimpleNamespace(status="active", current_period_end=datetime.now(timezone.utc) + timedelta(days=1), grace_period_ends_at=None, usage_limits={"leads": 100, "emails": 100})
    db = FakeDB([Result(row=row)])
    assert asyncio.run(auth.user_has_subscription_access(db, USER_ID)) is True
    compiled = db.statements[0].compile(dialect=postgresql.dialect())
    assert "stripe_subscriptions.user_id" in str(compiled)
    assert compiled.params["user_id_1"] == USER_ID


def test_subscription_table_has_per_user_ownership():
    assert stripe_subscriptions.c.user_id.primary_key is False
    assert not hasattr(stripe_subscriptions.c, "customer_id")


def test_lead_callback_cannot_persist_more_than_the_quota_reservation(monkeypatch):
    monkeypatch.setenv("N8N_CALLBACK_SECRET", "billing-callback-test")
    row = SimpleNamespace(request_id="run-a", total_count=2)
    db = FakeDB([Result(row=row), Result(), Result()])
    body = leads_router.LeadsCallbackRequest(
        request_id="run-a", status="completed", total_count=5,
        leads=[{"email": f"lead{i}@example.test"} for i in range(5)],
    )
    response = asyncio.run(leads_router.leads_callback(body, "billing-callback-test", db))
    result_update = next(statement for statement in db.statements if getattr(statement, "is_update", False) and getattr(statement, "table", None).name == "lead_results")
    values = result_update.compile(dialect=postgresql.dialect()).params
    assert response["message"] == "2 leads recorded"
    assert values["total_count"] == 2
    assert len(values["leads"]) == 2
