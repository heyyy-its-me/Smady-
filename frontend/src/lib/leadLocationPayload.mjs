const GLOBAL = "Global (all countries)";

export function hasUncommittedLocationQuery(query) {
  return typeof query === "string" && query.trim().length > 0;
}

/** Resolve a typed city name only when it identifies one available suggestion. */
export function findUniqueExactLocationOption(options, query) {
  const normalizedQuery = query.trim().toLocaleLowerCase();
  if (!normalizedQuery) return null;
  const matches = options.filter((option) => {
    const name = option.split(" · ", 1)[0].trim().toLocaleLowerCase();
    return name === normalizedQuery || option.trim().toLocaleLowerCase() === normalizedQuery;
  });
  return matches.length === 1 ? matches[0] : null;
}

/** Keep ISO country records available when the location endpoint is unavailable. */
export async function resolveLocationCountries(loadCountries, fallbackCountryNames, globalLabel = GLOBAL, fallbackCountryRows = []) {
  let responseCountries = [];
  let dynamicAvailable = true;
  let error = "";

  try {
    const response = await loadCountries();
    const rows = Array.isArray(response?.countries) ? response.countries : [];
    responseCountries = rows.filter((row) =>
      row && typeof row.name === "string" && row.name &&
      typeof row.code === "string" && row.code &&
      typeof row.geonameId === "number" && Number.isFinite(row.geonameId)
    );
    if (!responseCountries.length) {
      dynamicAvailable = false;
      error = "empty country response";
    }
  } catch (requestError) {
    dynamicAvailable = false;
    const status = requestError?.response?.status;
    error = status ? `HTTP ${status}` : "backend connection failed";
  }

  const countryRows = new Map();
  fallbackCountryRows.forEach((country) => {
    if (country && typeof country.code === "string" && typeof country.name === "string") {
      countryRows.set(country.code.toUpperCase(), country);
    }
  });
  responseCountries.forEach((country) => {
    const code = country.code.toUpperCase();
    const existing = countryRows.get(code);
    // Keep the existing UI/API country label; use GeoNames IDs and ISO codes internally.
    countryRows.set(code, { ...country, name: existing?.name || country.name });
  });
  const countries = [...countryRows.values()].sort((a, b) => a.name.localeCompare(b.name, "en"));

  const names = new Map();
  countries.map((country) => country.name).forEach((name) => {
    if (typeof name === "string" && name.trim()) names.set(name.trim().toLocaleLowerCase(), name.trim());
  });

  return {
    countries,
    options: [globalLabel, ...[...names.values()].sort((a, b) => a.localeCompare(b, "en"))],
    dynamicAvailable,
    error,
  };
}

export function locationLookupError(error) {
  const status = error?.response?.status;
  return status ? `HTTP ${status}` : "backend connection failed";
}

/** Build a unique dataset or country-scoped free-text city option for a query. */
export function resolveCityQueryCommit(query, cityOptions, selectedCountryRows, selectedCities = []) {
  const name = typeof query === "string" ? query.trim().replace(/,+$/, "").trim() : "";
  if (!name) return { ok: false, reason: "empty" };
  const exactMatches = cityOptions.filter((option) => option.city.name.trim().toLocaleLowerCase() === name.toLocaleLowerCase());
  if (exactMatches.length === 1) {
    const match = exactMatches[0];
    const duplicate = selectedCities.some((label) => cityOptions.some((option) =>
      option.label === label && option.country.code === match.country.code && option.city.name.trim().toLocaleLowerCase() === name.toLocaleLowerCase()
    ));
    return duplicate ? { ok: true, duplicate: true, label: match.label } : { ok: true, option: match, custom: Boolean(match.custom) };
  }
  if (exactMatches.length > 1) return { ok: false, reason: "ambiguous" };
  if (selectedCountryRows.length !== 1) return { ok: false, reason: "choose-country" };

  const country = selectedCountryRows[0];
  const duplicate = selectedCities.some((label) => cityOptions.some((option) =>
    option.label === label && option.country.code === country.code && option.city.name.trim().toLocaleLowerCase() === name.toLocaleLowerCase()
  ));
  if (duplicate) return { ok: true, duplicate: true, label: selectedCities.find((label) => cityOptions.some((option) => option.label === label && option.country.code === country.code && option.city.name.trim().toLocaleLowerCase() === name.toLocaleLowerCase())) };
  return {
    ok: true,
    custom: true,
    option: {
      label: `${name} · ${country.name}`,
      key: `custom:${country.code}:${name.toLocaleLowerCase()}`,
      country,
      city: { name, countryCode: country.code },
    },
  };
}

/** Build the country/state/city fields sent by the Leads form. */
export function buildLeadLocationPayload({
  selectedCountries,
  selectedCountryRows,
  selectedCities,
  cityOptions,
}) {
  const cityByLabel = new Map(cityOptions.map((option) => [option.label, option]));
  const countries = selectedCountries.includes(GLOBAL) ? ["Global"] : selectedCountries;
  const cities = selectedCities.flatMap((label) => {
    const option = cityByLabel.get(label);
    return option ? [option.city.name] : [];
  });
  const locationSelections = [];

  if (countries[0] === "Global") {
    locationSelections.push({ countryCode: "GLOBAL", countryName: "Global" });
  } else {
    selectedCountryRows.forEach((country) => {
      const countryCities = selectedCities.flatMap((label) => {
        const option = cityByLabel.get(label);
        return option?.country.code === country.code ? [option] : [];
      });
      if (!countryCities.length) {
        locationSelections.push({ countryCode: country.code, countryName: country.name });
      } else {
        countryCities.forEach(({ city }) => locationSelections.push({
          countryCode: country.code,
          countryName: country.name,
          ...(Number.isFinite(city.geonameId) ? { cityId: city.geonameId } : {}),
          cityName: city.name,
        }));
      }
    });
  }

  return { countries, states: [], cities, locationSelections };
}

// Free text has no verified city IDs or country associations.
export function buildTypedLocationPayload(countries, cityText) {
  const cities = cityText.split(",").map((city) => city.trim()).filter(Boolean);
  return { countries: [...countries], cities, states: [], locationSelections: [] };
}
