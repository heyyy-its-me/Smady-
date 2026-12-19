"""Authenticated country, region, and city lookup from a bundled GeoNames snapshot.

The API uses the GeoNames ``cities1000`` export and its country/admin-code files.
Runtime lookups have no upstream network or GeoNames-account dependency. See
``backend/data/geonames/README.md`` for attribution and snapshot details.
"""
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
import re
import zipfile

from fastapi import APIRouter, Depends, HTTPException, Query

from auth import get_current_user

router = APIRouter(prefix="/api/locations", tags=["locations"])
DATA_DIR = Path(__file__).resolve().parents[1] / "data" / "geonames"
_COUNTRY_CODE = re.compile(r"^[A-Z]{2}$")


@lru_cache(maxsize=1)
def _location_catalog():
    """Load the small GeoNames city subset once and index it by country."""
    countries: dict[str, dict] = {}
    country_file = DATA_DIR / "countryInfo.txt"
    if not country_file.is_file():
        raise RuntimeError("Bundled GeoNames country data is missing")
    with country_file.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip() or line.startswith("#"):
                continue
            fields = line.rstrip("\r\n").split("\t")
            if len(fields) <= 16:
                continue
            code, name = fields[0].upper(), fields[4]
            if _COUNTRY_CODE.fullmatch(code) and name and fields[16].isdigit():
                countries[code] = {
                    "name": name,
                    "code": code,
                    "geonameId": int(fields[16]),
                }

    regions_by_country: dict[str, dict[str, dict]] = defaultdict(dict)
    region_file = DATA_DIR / "admin1CodesASCII.txt"
    if not region_file.is_file():
        raise RuntimeError("Bundled GeoNames region data is missing")
    with region_file.open(encoding="utf-8") as stream:
        for line in stream:
            fields = line.rstrip("\r\n").split("\t")
            if len(fields) < 4:
                continue
            country_code, separator, region_code = fields[0].partition(".")
            if not separator or country_code not in countries or not region_code or not fields[1]:
                continue
            regions_by_country[country_code][region_code] = {
                "name": fields[1],
                "code": region_code,
                "geonameId": int(fields[3]) if fields[3].isdigit() else None,
                "countryCode": country_code,
            }

    cities_by_country: dict[str, list[tuple]] = defaultdict(list)
    cities_archive = DATA_DIR / "cities1000.zip"
    if not cities_archive.is_file():
        raise RuntimeError("Bundled GeoNames city data is missing")
    with zipfile.ZipFile(cities_archive) as archive:
        with archive.open("cities1000.txt") as stream:
            for raw_line in stream:
                fields = raw_line.decode("utf-8").rstrip("\r\n").split("\t")
                if len(fields) < 15 or fields[6] != "P":
                    continue
                geoname_id, name, country_code = fields[0], fields[1], fields[8].upper()
                if not geoname_id.isdigit() or not name or country_code not in countries:
                    continue
                admin_code = fields[10]
                region = regions_by_country.get(country_code, {}).get(admin_code)
                try:
                    population = int(fields[14] or 0)
                except ValueError:
                    population = 0
                cities_by_country[country_code].append((
                    int(geoname_id), name, country_code, admin_code,
                    region["name"] if region else "", population, name.casefold(),
                ))

    for rows in cities_by_country.values():
        rows.sort(key=lambda row: (-row[5], row[1].casefold(), row[0]))

    return countries, dict(regions_by_country), dict(cities_by_country)


def _country_code(value: str) -> str:
    code = value.strip().upper()
    if not _COUNTRY_CODE.fullmatch(code):
        raise HTTPException(status_code=422, detail="countryCode must be an ISO 3166-1 alpha-2 code")
    return code


def _country_record(code: str) -> dict:
    code = _country_code(code)
    country = _location_catalog()[0].get(code)
    if not country:
        raise HTTPException(status_code=404, detail="Country is not in the bundled location catalog")
    return country


def _regions(code: str) -> list[dict]:
    _country_record(code)
    rows = _location_catalog()[1].get(code, {})
    return sorted(rows.values(), key=lambda row: row["name"].casefold())


@router.get("/countries")
async def list_countries(_user: dict = Depends(get_current_user)):
    countries = sorted(_location_catalog()[0].values(), key=lambda row: row["name"].casefold())
    return {"countries": countries}


@router.get("/regions")
async def list_regions(countryCode: str = Query(...), _user: dict = Depends(get_current_user)):
    return {"regions": _regions(countryCode)}


@router.get("/cities")
async def list_cities(
    countryCode: str = Query(...),
    adminCode1: str | None = Query(None, min_length=1, max_length=20),
    q: str | None = Query(None, max_length=100),
    maxRows: int = Query(200, ge=1, le=1000),
    _user: dict = Depends(get_current_user),
):
    code = _country_code(countryCode)
    _country_record(code)
    region_code = adminCode1.strip() if adminCode1 else None
    if region_code and region_code.casefold() not in {row["code"].casefold() for row in _regions(code)}:
        raise HTTPException(status_code=422, detail="Region does not belong to the selected country")

    query = (q or "").strip().casefold()
    rows = _location_catalog()[2].get(code, [])
    matches = [
        row for row in rows
        if (not region_code or row[3].casefold() == region_code.casefold())
        and (not query or query in row[6])
    ]
    if query:
        matches.sort(key=lambda row: (0 if row[6].startswith(query) else 1, -row[5], row[1].casefold(), row[0]))
    cities = [
        {
            "name": row[1],
            "geonameId": row[0],
            "countryCode": row[2],
            "adminCode1": row[3],
            "adminName1": row[4],
        }
        for row in matches[:maxRows]
    ]
    return {"cities": cities}


async def validate_location_selections(selections: list[dict]):
    """Validate submitted country/city IDs against the same offline catalog."""
    countries, regions_by_country, cities_by_country = _location_catalog()
    for selection in selections:
        code = str(selection.get("countryCode", "")).upper()
        if code == "GLOBAL":
            if selection.get("regionCode") or selection.get("regionName") or selection.get("cityId") or selection.get("cityName"):
                raise HTTPException(status_code=422, detail="Global targeting cannot include a region or city")
            continue
        country = countries.get(code)
        if not country:
            raise HTTPException(status_code=422, detail="Selected country is not supported")
        # Keep the established frontend display-name contract. The ISO code
        # determines data ownership; countryName is the existing actor-facing label.
        if not str(selection.get("countryName", "")).strip():
            raise HTTPException(status_code=422, detail="Selected country name is required")

        region_code = str(selection.get("regionCode") or "")
        region_name = str(selection.get("regionName") or "")
        if region_code or region_name:
            region = regions_by_country.get(code, {}).get(region_code)
            if not region or region["name"].casefold() != region_name.casefold():
                raise HTTPException(status_code=422, detail="Selected region does not belong to the selected country")

        city_name = str(selection.get("cityName") or "").strip()
        city_id = selection.get("cityId")
        if city_id is not None and not city_name:
            raise HTTPException(status_code=422, detail="A city selection must include its name")
        if city_name:
            candidates = [
                row for row in cities_by_country.get(code, [])
                if row[1].casefold() == city_name.casefold()
                and (not region_code or row[3].casefold() == region_code.casefold())
            ]
            if city_id is not None:
                if not any(row[0] == city_id for row in candidates):
                    raise HTTPException(status_code=422, detail="Selected city does not belong to the selected country")
            elif len(candidates) == 1:
                continue
            elif len(candidates) > 1:
                raise HTTPException(status_code=422, detail="City selection must include an unambiguous city ID")
            elif any(
                row[1].casefold() == city_name.casefold()
                for other_code, rows in cities_by_country.items()
                if other_code != code
                for row in rows
            ):
                raise HTTPException(status_code=422, detail="Selected city exists in another country; choose a matching city suggestion")
            # A name absent from the bundled snapshot is an explicitly scoped
            # user-entered city; preserve it for the existing webhook contract.
