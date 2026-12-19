const GLOBAL = "Global (all countries)";

/** Build the country/state/city fields sent by the Leads form. */
export function buildLeadLocationPayload({
  selectedCountries,
  selectedCountryRows,
  selectedRegions,
  regionOptions,
  selectedCities,
  cityOptions,
}) {
  const regionByLabel = new Map(regionOptions.map((option) => [option.label, option]));
  const cityByLabel = new Map(cityOptions.map((option) => [option.label, option]));
  const countries = selectedCountries.includes(GLOBAL) ? ["Global"] : selectedCountries;
  const states = selectedRegions.flatMap((label) => {
    const option = regionByLabel.get(label);
    return option ? [option.region.name] : [];
  });
  const cities = selectedCities.flatMap((label) => {
    const option = cityByLabel.get(label);
    return option ? [option.city.name] : [];
  });
  const locationSelections = [];

  if (countries[0] === "Global") {
    locationSelections.push({ countryCode: "GLOBAL", countryName: "Global" });
  } else {
    selectedCountryRows.forEach((country) => {
      const countryRegions = selectedRegions.flatMap((label) => {
        const option = regionByLabel.get(label);
        return option?.country.code === country.code ? [option] : [];
      });
      if (!countryRegions.length) locationSelections.push({ countryCode: country.code, countryName: country.name });
      countryRegions.forEach((regionOption) => {
        const regionCities = selectedCities.flatMap((label) => {
          const option = cityByLabel.get(label);
          return option?.region.geonameId === regionOption.region.geonameId ? [option] : [];
        });
        if (!regionCities.length) {
          locationSelections.push({ countryCode: country.code, countryName: country.name, regionCode: regionOption.region.code, regionName: regionOption.region.name });
        }
        regionCities.forEach(({ city, region }) => locationSelections.push({
          countryCode: country.code,
          countryName: country.name,
          regionCode: region.code,
          regionName: region.name,
          cityId: city.geonameId,
          cityName: city.name,
        }));
      });
    });
  }

  return { countries, states, cities, locationSelections };
}
