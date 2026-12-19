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

/** Keep country selection usable when the authenticated location service is down. */
export async function resolveLocationCountries(loadCountries, fallbackCountryNames, globalLabel = GLOBAL) {
  let countries = [];
  let dynamicAvailable = true;

  try {
    const response = await loadCountries();
    const rows = Array.isArray(response?.countries) ? response.countries : [];
    countries = rows.filter((row) =>
      row && typeof row.name === "string" && row.name &&
      typeof row.code === "string" && row.code &&
      typeof row.geonameId === "number" && Number.isFinite(row.geonameId)
    );
    if (!countries.length) dynamicAvailable = false;
  } catch {
    dynamicAvailable = false;
  }

  const names = new Map();
  [...fallbackCountryNames, ...countries.map((country) => country.name)].forEach((name) => {
    if (typeof name === "string" && name.trim()) names.set(name.trim().toLocaleLowerCase(), name.trim());
  });

  return {
    countries,
    options: [globalLabel, ...[...names.values()].sort((a, b) => a.localeCompare(b, "en"))],
    dynamicAvailable,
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
          cityId: city.geonameId,
          cityName: city.name,
        }));
      }
    });
  }

  return { countries, states: [], cities, locationSelections };
}
