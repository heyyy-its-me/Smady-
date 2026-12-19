"""Authenticated location lookup backed by GeoNames.

The GeoNames username is sent only from the backend. Responses are cached in
process for 12 hours to avoid repeatedly consuming the upstream request quota.
"""
import os
import re
import time
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

from auth import get_current_user

router = APIRouter(prefix="/api/locations", tags=["locations"])
GEONAMES_BASE_URL = "https://secure.geonames.org"
CACHE_SECONDS = 12 * 60 * 60
_cache: dict[str, tuple[float, Any]] = {}
_COUNTRY_CODE = re.compile(r"^[A-Z]{2}$")


def _cached(key: str):
    entry = _cache.get(key)
    if entry and entry[0] > time.monotonic():
        return entry[1]
    return None


def _remember(key: str, value: Any):
    _cache[key] = (time.monotonic() + CACHE_SECONDS, value)
    return value


async def _geonames(path: str, params: dict[str, Any]) -> dict:
    username = os.environ.get("GEONAMES_USERNAME", "").strip()
    if not username:
        raise HTTPException(status_code=503, detail="Location lookup is not configured")
    request_params = {**params, "username": username, "style": "FULL"}
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            response = await client.get(f"{GEONAMES_BASE_URL}/{path}", params=request_params)
            response.raise_for_status()
            data = response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(status_code=502, detail="Location provider is unavailable") from exc
    if "status" in data:
        raise HTTPException(status_code=502, detail="Location provider rejected the lookup")
    return data


def _country_code(value: str) -> str:
    code = value.strip().upper()
    if not _COUNTRY_CODE.fullmatch(code):
        raise HTTPException(status_code=422, detail="countryCode must be an ISO 3166-1 alpha-2 code")
    return code


@router.get("/countries")
async def list_countries(_user: dict = Depends(get_current_user)):
    cached = _cached("countries")
    if cached is not None:
        return {"countries": cached}
    data = await _geonames("countryInfoJSON", {})
    countries = [
        {"name": row["countryName"], "code": row["countryCode"].upper(), "geonameId": row["geonameId"]}
        for row in data.get("geonames", [])
        if row.get("countryName") and row.get("countryCode") and row.get("geonameId")
    ]
    countries.sort(key=lambda row: row["name"].casefold())
    return {"countries": _remember("countries", countries)}


async def _country_record(code: str) -> dict:
    code = _country_code(code)
    cached = _cached(f"country:{code}")
    if cached is not None:
        return cached
    data = await _geonames("countryInfoJSON", {"country": code})
    row = next((item for item in data.get("geonames", []) if item.get("countryCode", "").upper() == code), None)
    if not row:
        raise HTTPException(status_code=404, detail="Country not found")
    return _remember(f"country:{code}", row)


async def _regions(code: str) -> list[dict]:
    code = _country_code(code)
    cached = _cached(f"regions:{code}")
    if cached is not None:
        return cached
    country = await _country_record(code)
    data = await _geonames("childrenJSON", {"geonameId": country["geonameId"], "maxRows": 1000})
    regions = [
        {
            "name": row.get("name", ""),
            "code": row.get("adminCode1", ""),
            "geonameId": row.get("geonameId"),
            "countryCode": code,
        }
        for row in data.get("geonames", [])
        if row.get("name") and row.get("adminCode1") and str(row.get("fcode", "")).startswith("ADM1")
    ]
    regions.sort(key=lambda row: row["name"].casefold())
    return _remember(f"regions:{code}", regions)


@router.get("/regions")
async def list_regions(countryCode: str = Query(...), _user: dict = Depends(get_current_user)):
    return {"regions": await _regions(countryCode)}


@router.get("/cities")
async def list_cities(
    countryCode: str = Query(...),
    adminCode1: str | None = Query(None, min_length=1, max_length=20),
    _user: dict = Depends(get_current_user),
):
    code = _country_code(countryCode)
    region = None
    if adminCode1:
        region_code = adminCode1.strip()
        regions = await _regions(code)
        region = next((row for row in regions if row["code"].casefold() == region_code.casefold()), None)
        if not region:
            raise HTTPException(status_code=422, detail="Region does not belong to the selected country")
    country = await _country_record(code)
    key = f"cities:{code}:{region['code'] if region else 'all'}"
    cached = _cached(key)
    if cached is not None:
        return {"cities": cached}
    params = {
        # GeoNames requires a text query; country and feature filters scope results.
        "q": country["countryName"],
        "country": code,
        "featureClass": "P",
        "cities": "cities1000",
        "maxRows": 1000,
    }
    if region:
        params["adminCode1"] = region["code"]
    data = await _geonames("searchJSON", params)
    cities = [
        {
            "name": row.get("name", ""),
            "geonameId": row.get("geonameId"),
            "countryCode": code,
            "adminCode1": row.get("adminCode1", ""),
            "adminName1": row.get("adminName1", ""),
        }
        for row in data.get("geonames", [])
        if row.get("name") and row.get("geonameId")
    ]
    cities.sort(key=lambda row: row["name"].casefold())
    return {"cities": _remember(key, cities)}


async def validate_location_selections(selections: list[dict[str, Any]]):
    """Validate submitted IDs and parent codes against GeoNames before n8n runs."""
    for selection in selections:
        code = str(selection.get("countryCode", "")).upper()
        if code == "GLOBAL":
            if selection.get("regionCode") or selection.get("cityId"):
                raise HTTPException(status_code=422, detail="Global targeting cannot include a region or city")
            continue
        country = await _country_record(code)
        if str(country.get("countryName", "")).casefold() != str(selection.get("countryName", "")).casefold():
            raise HTTPException(status_code=422, detail="Selected country does not match its country code")
        region_code = selection.get("regionCode")
        region_name = selection.get("regionName")
        if region_code:
            region = next((row for row in await _regions(code) if row["code"].casefold() == str(region_code).casefold()), None)
            if not region or region["name"].casefold() != str(region_name or "").casefold():
                raise HTTPException(status_code=422, detail="Selected region does not belong to the selected country")
        city_id = selection.get("cityId")
        city_name = selection.get("cityName")
        if city_id is not None:
            if not city_name:
                raise HTTPException(status_code=422, detail="A city selection must include its name")
            cities = await list_cities(code, str(region_code) if region_code else None, {})
            if not any(row["geonameId"] == city_id and row["name"].casefold() == str(city_name).casefold() for row in cities["cities"]):
                raise HTTPException(status_code=422, detail="Selected city does not belong to the selected country")
