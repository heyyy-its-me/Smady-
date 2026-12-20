export type LeadLocationCountry = { name: string; code: string; geonameId: number };
export type LeadLocationRegion = { name: string; code: string; geonameId: number; countryCode: string };
export type LeadLocationCity = { name: string; geonameId?: number; countryCode: string; adminCode1?: string; adminName1?: string };
export type LeadLocationOption = {
  label: string;
  key: string;
  country: LeadLocationCountry;
  city: LeadLocationCity;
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
export function findUniqueExactLocationOption(options: string[], query: string): string | null;
export function hasUncommittedLocationQuery(query: string): boolean;
export function resolveCityQueryCommit(
  query: string,
  cityOptions: Array<LeadLocationOption & { custom?: boolean }>,
  selectedCountryRows: LeadLocationCountry[],
  selectedCities?: string[],
): { ok: boolean; reason?: string; duplicate?: boolean; label?: string; custom?: boolean; option?: LeadLocationOption & { custom?: boolean } };
export function buildLeadLocationPayload(input: {
  selectedCountries: string[];
  selectedCountryRows: LeadLocationCountry[];
  selectedCities: string[];
  cityOptions: LeadLocationOption[];
}): LeadLocationPayload;

export function resolveLocationCountries(
  loadCountries: () => Promise<{ countries?: unknown }>,
  fallbackCountryNames: string[],
  globalLabel?: string,
  fallbackCountryRows?: Array<{ name: string; code: string; geonameId: number }>,
): Promise<{
  countries: Array<{ name: string; code: string; geonameId: number }>;
  options: string[];
  dynamicAvailable: boolean;
  error: string;
}>;
export function locationLookupError(error: unknown): string;

export function buildTypedLocationPayload(countries: string[], cityText: string): {
  countries: string[];
  cities: string[];
  states: [];
  locationSelections: [];
};
