export function buildIcpCountryPayload(selectedCountries: string[]) {
  return { countries: [...selectedCountries] };
}
