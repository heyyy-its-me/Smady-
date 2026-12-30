import asyncio
import os
import sys
from pathlib import Path

import pytest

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

from routers import icp_router  # noqa: E402


class FakeResponse:
    def raise_for_status(self):
        return None

    def json(self):
        return {
            "analysis": {
                "target_industries": ["Unrequested Industry"],
                "sub_industries": ["Unrequested Segment"],
                "industries": [],
                "positioning": "Workflow automation for retail operations",
            },
            "buyer_persona": {"role": ["Retail Operations Director"], "pain_points": ["Manual stock updates"]},
            "gtm_strategy": {"target_countries": ["Unrequested Country"]},
        }


class FakeHttpClient:
    def __init__(self, captured):
        self.captured = captured

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return None

    async def post(self, _url, json):
        self.captured.append(json)
        return FakeResponse()


class FakeDB:
    def __init__(self):
        self.commits = 0
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)
        return None

    async def commit(self):
        self.commits += 1


def request_body():
    return icp_router.ICPGenerateRequest(
        productName="StockPilot",
        productDescription="Inventory software tracks stock and automates reorder alerts for independent retailers.",
        companyName="Northwind Tools",
        companyDetails="We serve independent retailers across North America with a small product team.",
        countries=["Canada"],
        targetIndustries=["Trading, Retail & Wholesale"],
        subIndustries=["Retail"],
        businessStage="Growth",
        priority="Quality",
    )


@pytest.mark.parametrize("field", ["productDescription", "companyDetails"])
@pytest.mark.parametrize("value", ["We sell things", "stuff", "   ", "We provide business solutions"])
def test_vague_product_or_company_description_is_rejected(field, value):
    values = request_body().model_dump()
    values[field] = value
    with pytest.raises(ValueError, match="specific words"):
        icp_router.ICPGenerateRequest(**values)


def test_specific_product_and_company_descriptions_are_accepted():
    assert request_body().productDescription.startswith("Inventory software")


def test_generation_passes_company_context_and_keeps_explicit_markets_grounded(monkeypatch):
    captured_payloads = []

    async def no_rate_limit(*_args, **_kwargs):
        return None

    monkeypatch.setattr(icp_router, "enforce_rate_limit", no_rate_limit)
    monkeypatch.setattr(icp_router.httpx, "AsyncClient", lambda **_kwargs: FakeHttpClient(captured_payloads))
    monkeypatch.setenv("ICP_ENGINE_API_URL", "https://icp.test/generate")
    db = FakeDB()

    response = asyncio.run(icp_router.generate_icp(request_body(), {"id": "user-1"}, db))

    assert response["status"] == "completed"
    assert captured_payloads[0]["company_details"] == request_body().companyDetails
    insert_statement = next(
        statement for statement in db.statements
        if getattr(statement, "is_insert", False) and statement.table.name == "icp_profiles"
    )
    stored_result = insert_statement.compile().params["result"]
    assert stored_result["targetIndustries"] == ["Trading, Retail & Wholesale"]
    assert stored_result["subIndustries"] == ["Retail"]
    assert stored_result["industry"] == ["Retail"]
    assert stored_result["geography"] == ["Canada"]
    assert db.commits == 1
