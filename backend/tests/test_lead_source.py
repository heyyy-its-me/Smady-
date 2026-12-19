"""Focused tests for required source selection and n8n payload propagation."""
import asyncio
import os
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

# The route module creates a SQLAlchemy engine on import; these placeholders are
# sufficient because this test replaces the DB session and never opens a connection.
for key, value in {
    "DB_HOST": "localhost",
    "DB_PORT": "5432",
    "DB_USER": "test",
    "DB_PASSWORD": "test",
    "PG_DATABASE": "test",
    "DB_SCHEMA": "public",
}.items():
    os.environ.setdefault(key, value)

import routers.leads_router as leads_router  # noqa: E402


class FakeDatabase:
    async def execute(self, *_args, **_kwargs):
        return None

    async def commit(self):
        return None


@pytest.mark.parametrize("source", ["linkedin", "google_maps"])
@pytest.mark.parametrize(
    "countries",
    [
        ["Canada"],
        ["United States"],
        ["United Arab Emirates"],
        ["India"],
        ["United States", "Canada"],
        ["United Arab Emirates", "India"],
    ],
)
def test_selected_lead_source_and_countries_reach_webhook(monkeypatch, source, countries):
    captured = {}

    monkeypatch.setattr(leads_router, "is_webhook_configured", lambda _kind: True)

    async def allow_rate_limited_test(_db, *_args, **_kwargs):
        return None

    monkeypatch.setattr(leads_router, "enforce_rate_limit", allow_rate_limited_test)

    async def capture_webhook(kind, payload):
        captured["kind"] = kind
        captured["payload"] = payload
        return True

    monkeypatch.setattr(leads_router, "trigger_webhook", capture_webhook)
    monkeypatch.setenv("PUBLIC_BACKEND_URL", "https://backend.example")
    request = leads_router.LeadsGenerateRequest(leadSource=source, countries=countries)
    user = {"id": "user-1", "customer_id": "customer-1"}

    asyncio.run(leads_router.generate_leads(request, user, FakeDatabase()))

    assert captured["kind"] == "leads"
    assert captured["payload"]["leadSource"] == source
    assert captured["payload"]["countries"] == countries


def test_lead_source_is_required_and_restricted_to_supported_values():
    with pytest.raises(ValidationError):
        leads_router.LeadsGenerateRequest()
    with pytest.raises(ValidationError):
        leads_router.LeadsGenerateRequest(leadSource="other")


@pytest.mark.parametrize("source", ["linkedin", "google_maps"])
def test_location_selections_reach_webhook_for_each_source(monkeypatch, source):
    captured = {}
    monkeypatch.setattr(leads_router, "is_webhook_configured", lambda _kind: True)

    async def allow_rate_limited_test(_db, *_args, **_kwargs):
        return None

    async def capture_webhook(kind, payload):
        captured["kind"] = kind
        captured["payload"] = payload
        return True

    async def accept_locations(_selections):
        return None

    monkeypatch.setattr(leads_router, "enforce_rate_limit", allow_rate_limited_test)
    monkeypatch.setattr(leads_router, "trigger_webhook", capture_webhook)
    monkeypatch.setattr(leads_router, "validate_location_selections", accept_locations)
    monkeypatch.setenv("PUBLIC_BACKEND_URL", "https://backend.example")
    request = leads_router.LeadsGenerateRequest(
        leadSource=source,
        countries=["India"],
        cities=["Bengaluru", "Hyderabad"],
        targetIndustries=["Technology & Software"],
        subIndustries=["B2B SaaS"],
        roles=["Founder"],
        companySize="50-200",
        locationSelections=[{
            "countryCode": "IN",
            "countryName": "India",
            "cityId": 1277333,
            "cityName": "Bengaluru",
        }, {
            "countryCode": "IN",
            "countryName": "India",
            "cityId": 1269843,
            "cityName": "Hyderabad",
        }],
        leadCount=75,
    )
    asyncio.run(leads_router.generate_leads(request, {"id": "user-1", "customer_id": "customer-1"}, FakeDatabase()))

    assert captured["kind"] == "leads"
    assert captured["payload"]["leadSource"] == source
    assert captured["payload"]["countries"] == ["India"]
    assert captured["payload"]["states"] == []
    assert captured["payload"]["cities"] == ["Bengaluru", "Hyderabad"]
    assert [row["cityName"] for row in captured["payload"]["locationSelections"]] == ["Bengaluru", "Hyderabad"]
    assert captured["payload"]["targetIndustries"] == ["Technology & Software"]
    assert captured["payload"]["subIndustries"] == ["B2B SaaS"]
    assert captured["payload"]["roles"] == ["Founder"]
    assert captured["payload"]["companySize"] == "50-200"
    assert captured["payload"]["leadCount"] == 75
    assert captured["payload"]["request_id"]
    assert captured["payload"]["user_id"] == "user-1"
    assert captured["payload"]["customer_id"] == "customer-1"
    assert captured["payload"]["callback_url"] == "https://backend.example/api/leads/callback"


def test_webhook_rejection_does_not_return_pending(monkeypatch):
    monkeypatch.setattr(leads_router, "is_webhook_configured", lambda _kind: True)

    async def allow_rate_limited_test(_db, *_args, **_kwargs):
        return None

    async def reject_webhook(_kind, _payload):
        return False

    monkeypatch.setattr(leads_router, "enforce_rate_limit", allow_rate_limited_test)
    monkeypatch.setattr(leads_router, "trigger_webhook", reject_webhook)
    monkeypatch.setenv("PUBLIC_BACKEND_URL", "https://backend.example")
    request = leads_router.LeadsGenerateRequest(leadSource="linkedin", countries=["India"])

    result = asyncio.run(leads_router.generate_leads(
        request,
        {"id": "user-1", "customer_id": "customer-1"},
        FakeDatabase(),
    ))

    assert result["status"] == "failed"
    assert result["status"] != "pending"
    assert "request_id" in result
