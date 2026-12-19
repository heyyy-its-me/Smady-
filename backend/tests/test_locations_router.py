"""Country, region, and city lookup coverage using mocked GeoNames responses."""
import asyncio
import os
import sys
from pathlib import Path

import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
for key, value in {
    "DB_HOST": "localhost", "DB_PORT": "5432", "DB_USER": "test",
    "DB_PASSWORD": "test", "PG_DATABASE": "test", "DB_SCHEMA": "public",
}.items():
    os.environ.setdefault(key, value)

import routers.locations_router as locations_router  # noqa: E402


@pytest.fixture(autouse=True)
def clear_location_cache():
    locations_router._cache.clear()


def test_dynamic_india_and_uae_regions_and_cities(monkeypatch):
    monkeypatch.setenv("GEONAMES_USERNAME", "test-user")
    calls = []

    async def fake_geonames(path, params):
        calls.append((path, params))
        if path == "countryInfoJSON" and not params.get("country"):
            return {"geonames": [
                {"countryName": "India", "countryCode": "IN", "geonameId": 1269750},
                {"countryName": "United Arab Emirates", "countryCode": "AE", "geonameId": 290557},
            ]}
        if path == "countryInfoJSON":
            return {"geonames": [{
                "countryName": "India" if params["country"] == "IN" else "United Arab Emirates",
                "countryCode": params["country"],
                "geonameId": 1269750 if params["country"] == "IN" else 290557,
            }]}
        if path == "childrenJSON" and params["geonameId"] == 1269750:
            return {"geonames": [
                {"name": "Telangana", "adminCode1": "TG", "geonameId": 1255053, "fcode": "ADM1"},
                {"name": "Andhra Pradesh", "adminCode1": "AP", "geonameId": 1278629, "fcode": "ADM1"},
                {"name": "Delhi", "adminCode1": "DL", "geonameId": 1273294, "fcode": "ADM1"},
            ]}
        if path == "childrenJSON":
            return {"geonames": [
                {"name": "Dubai", "adminCode1": "03", "geonameId": 292224, "fcode": "ADM1"},
                {"name": "Abu Dhabi", "adminCode1": "01", "geonameId": 292968, "fcode": "ADM1"},
                {"name": "Sharjah", "adminCode1": "06", "geonameId": 292672, "fcode": "ADM1"},
            ]}
        if path == "searchJSON":
            return {"geonames": [{
                "name": params["q"], "geonameId": 292223,
                "adminCode1": params.get("adminCode1", ""),
            }]}
        raise AssertionError((path, params))

    monkeypatch.setattr(locations_router, "_geonames", fake_geonames)
    countries = asyncio.run(locations_router.list_countries({}))
    assert {row["code"] for row in countries["countries"]} == {"IN", "AE"}

    india = asyncio.run(locations_router.list_regions("IN", {}))
    assert {row["name"] for row in india["regions"]} == {"Telangana", "Andhra Pradesh", "Delhi"}
    uae = asyncio.run(locations_router.list_regions("AE", {}))
    assert {row["name"] for row in uae["regions"]} == {"Dubai", "Abu Dhabi", "Sharjah"}
    cities = asyncio.run(locations_router.list_cities("AE", "03", {}))
    assert cities["cities"][0]["countryCode"] == "AE"
    assert cities["cities"][0]["adminCode1"] == "03"
    assert any(path == "searchJSON" and params["country"] == "AE" and params["adminCode1"] == "03" for path, params in calls)


def test_region_from_another_country_is_rejected(monkeypatch):
    monkeypatch.setenv("GEONAMES_USERNAME", "test-user")

    async def fake_geonames(path, params):
        if path == "countryInfoJSON":
            return {"geonames": [{"countryName": "India", "countryCode": "IN", "geonameId": 1}]}
        if path == "childrenJSON":
            return {"geonames": [{"name": "Telangana", "adminCode1": "TG", "geonameId": 2, "fcode": "ADM1"}]}
        raise AssertionError(path)

    monkeypatch.setattr(locations_router, "_geonames", fake_geonames)
    with pytest.raises(Exception, match="Region does not belong"):
        asyncio.run(locations_router.list_cities("IN", "03", {}))


def test_country_wide_city_lookup_returns_cities_without_region_selection(monkeypatch):
    monkeypatch.setenv("GEONAMES_USERNAME", "test-user")
    calls = []

    async def fake_geonames(path, params):
        calls.append((path, params))
        if path == "countryInfoJSON":
            return {"geonames": [{"countryName": "India", "countryCode": "IN", "geonameId": 1269750}]}
        if path == "searchJSON":
            return {"geonames": [
                {"name": "Hyderabad", "geonameId": 1269843, "adminCode1": "TG", "adminName1": "Telangana"},
                {"name": "Mumbai", "geonameId": 1275339, "adminCode1": "16", "adminName1": "Maharashtra"},
            ]}
        raise AssertionError((path, params))

    monkeypatch.setattr(locations_router, "_geonames", fake_geonames)
    result = asyncio.run(locations_router.list_cities("IN", None, {}))

    assert [row["name"] for row in result["cities"]] == ["Hyderabad", "Mumbai"]
    assert all(row["countryCode"] == "IN" for row in result["cities"])
    assert {row["adminName1"] for row in result["cities"]} == {"Telangana", "Maharashtra"}
    path, params = next(call for call in calls if call[0] == "searchJSON")
    assert params["country"] == "IN"
    assert "adminCode1" not in params


def test_city_selection_validates_without_region_code(monkeypatch):
    monkeypatch.setenv("GEONAMES_USERNAME", "test-user")

    async def fake_geonames(path, params):
        if path == "countryInfoJSON":
            return {"geonames": [{"countryName": "United Arab Emirates", "countryCode": "AE", "geonameId": 290557}]}
        if path == "searchJSON":
            return {"geonames": [{"name": "Dubai", "geonameId": 292223, "adminCode1": "03"}]}
        raise AssertionError((path, params))

    monkeypatch.setattr(locations_router, "_geonames", fake_geonames)
    asyncio.run(locations_router.validate_location_selections([{
        "countryCode": "AE",
        "countryName": "United Arab Emirates",
        "cityId": 292223,
        "cityName": "Dubai",
    }]))


def test_geonames_credential_is_required_server_side(monkeypatch):
    monkeypatch.delenv("GEONAMES_USERNAME", raising=False)
    with pytest.raises(Exception, match="Location lookup is not configured"):
        asyncio.run(locations_router._geonames("countryInfoJSON", {}))
