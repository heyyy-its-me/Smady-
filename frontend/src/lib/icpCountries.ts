export const ICP_COUNTRIES = [
  "United States",
  "United Kingdom",
  "United Arab Emirates",
  "Canada",
  "Germany",
  "India",
];

export function buildIcpCountryPayload(selectedCountries: string[]) {
  return { countries: [...selectedCountries] };
}
