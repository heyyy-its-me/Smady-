# Offline location data

The location API uses a bundled snapshot of GeoNames data so Preview and Render
lookups do not depend on the GeoNames web service or a `GEONAMES_USERNAME`.

- `cities1000.zip`: GeoNames populated places with population at least 1,000.
- `countryInfo.txt`: country names, ISO codes, and GeoNames country IDs.
- `admin1CodesASCII.txt`: first-level region/state names and codes.
- Snapshot downloaded from [GeoNames export](https://download.geonames.org/export/dump/) on 2026-12-19.

GeoNames data is provided under the [Creative Commons Attribution 4.0
License](https://creativecommons.org/licenses/by/4.0/). Attribution: **GeoNames
Geographical Database**, https://www.geonames.org/.

The API returns the most populous 200 cities by default and supports country-
scoped text search (up to 1,000 matches) so less populous cities remain
discoverable. Replace these files together when refreshing the snapshot.
