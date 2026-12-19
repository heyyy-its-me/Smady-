export type LeadLocationCountry = { name: string; code: string; geonameId: number };
export type LeadLocationRegion = { name: string; code: string; geonameId: number; countryCode: string };
export type LeadLocationCity = { name: string; geonameId: number; countryCode: string; adminCode1: string };
export type LeadLocationOption = {
  label: string;
  key: string;
  country: LeadLocationCountry;
  region: LeadLocationRegion;
  city?: LeadLocationCity;
};
export type LeadLocationPayload = {
  countries: string[];
  states: string[];
  cities: string[];
  locationSelections: Array<{
    countryCode: string;
    countryName: string;
    regionCode?: string;
    regionName?: string;
    cityId?: number;
    cityName?: string;
  }>;
};
export function buildLeadLocationPayload(input: {
  selectedCountries: string[];
  selectedCountryRows: LeadLocationCountry[];
  selectedRegions: string[];
  regionOptions: LeadLocationOption[];
  selectedCities: string[];
  cityOptions: LeadLocationOption[];
}): LeadLocationPayload;

export function resolveLocationCountries(
  loadCountries: () => Promise<{ countries?: unknown }>,
  fallbackCountryNames: string[],
  globalLabel?: string,
): Promise<{
  countries: Array<{ name: string; code: string; geonameId: number }>;
  options: string[];
  dynamicAvailable: boolean;
}>;
