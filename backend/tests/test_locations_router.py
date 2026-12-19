"""Offline GeoNames country/region/city lookup and selection validation tests."""
import asyncio
import os
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
for key, value in {
    "DB_HOST": "localhost", "DB_PORT": "5432", "DB_USER": "test",
    "DB_PASSWORD": "test", "PG_DATABASE": "test", "DB_SCHEMA": "public",
}.items():
    os.environ.setdefault(key, value)

import routers.locations_router as locations_router  # noqa: E402


def test_country_regions_and_cities_load_without_geonames_credentials(monkeypatch):
    monkeypatch.delenv("GEONAMES_USERNAME", raising=False)

    countries = asyncio.run(locations_router.list_countries({}))
    country_by_code = {row["code"]: row for row in countries["countries"]}
    assert country_by_code["IN"]["name"] == "India"
    assert country_by_code["AE"]["name"] == "United Arab Emirates"
    assert country_by_code["CA"]["name"] == "Canada"
    assert country_by_code["US"]["name"] == "United States"

    india_regions = {row["name"] for row in asyncio.run(locations_router.list_regions("IN", {}))["regions"]}
    assert {"Telangana", "Andhra Pradesh", "Delhi"}.issubset(india_regions)
    uae_regions = {row["name"] for row in asyncio.run(locations_router.list_regions("AE", {}))["regions"]}
    assert {"Dubai", "Abu Dhabi", "Sharjah"}.issubset(uae_regions)

    examples = [("AE", "Dubai"), ("IN", "Hyderabad"), ("IN", "Bengaluru"), ("CA", "Toronto"), ("US", "New York City")]
    for country_code, city_name in examples:
        result = asyncio.run(locations_router.list_cities(country_code, None, city_name, 200, {}))
        assert any(row["name"].casefold() == city_name.casefold() for row in result["cities"])
        assert all(row["countryCode"] == country_code for row in result["cities"])


def test_city_search_is_country_scoped_and_returns_region_metadata():
    dubai = asyncio.run(locations_router.list_cities("AE", None, "Dubai", 200, {}))["cities"]
    assert any(row["name"] == "Dubai" and row["adminName1"] == "Dubai" for row in dubai)
    toronto = asyncio.run(locations_router.list_cities("CA", None, "Toronto", 200, {}))["cities"]
    assert all(row["countryCode"] == "CA" for row in toronto)


def test_country_only_lookup_is_bounded_and_region_filter_is_enforced():
    cities = asyncio.run(locations_router.list_cities("IN", None, None, 20, {}))["cities"]
    assert len(cities) == 20
    assert all(row["countryCode"] == "IN" for row in cities)

    telangana = asyncio.run(locations_router.list_regions("IN", {}))["regions"]
    region_code = next(row["code"] for row in telangana if row["name"] == "Telangana")
    region_cities = asyncio.run(locations_router.list_cities("IN", region_code, "Hyderabad", 50, {}))["cities"]
    assert any(row["name"] == "Hyderabad" for row in region_cities)
    with pytest.raises(HTTPException, match="Region does not belong"):
        asyncio.run(locations_router.list_cities("IN", "ZZ", None, 50, {}))


def test_location_selection_rejects_country_city_mismatch():
    with pytest.raises(HTTPException) as error:
        asyncio.run(locations_router.validate_location_selections([{
            "countryCode": "IN",
            "countryName": "India",
            "cityId": 292223,
            "cityName": "Dubai",
        }]))
    assert error.value.status_code == 422


def test_location_selection_preserves_existing_display_label():
    asyncio.run(locations_router.validate_location_selections([{
        "countryCode": "AE",
        "countryName": "United Arab Emirates",
        "cityId": 292223,
        "cityName": "Dubai",
    }]))


def test_location_selection_rejects_known_city_id_from_another_country():
    with pytest.raises(HTTPException, match="does not belong"):
        asyncio.run(locations_router.validate_location_selections([{
            "countryCode": "IN", "countryName": "India", "cityId": 292223, "cityName": "Dubai",
        }]))


def test_location_selection_accepts_explicit_unknown_city_with_country_association():
    asyncio.run(locations_router.validate_location_selections([{
        "countryCode": "IN", "countryName": "India", "cityName": "New Locality Not In Snapshot",
    }]))


def test_global_targeting_cannot_include_a_city():
    with pytest.raises(HTTPException, match="Global targeting cannot include"):
        asyncio.run(locations_router.validate_location_selections([{
            "countryCode": "GLOBAL", "countryName": "Global",
            "cityId": 292223, "cityName": "Dubai",
        }]))
