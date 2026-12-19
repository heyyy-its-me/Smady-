import { useEffect, useMemo, useState } from "react";
import { Globe2, MapPin } from "lucide-react";
import { api } from "@/lib/api";
import { MultiSelectDropdown } from "@/components/smady/MultiSelectDropdown";
import { toast } from "@/components/ui/sonner";
import { buildLeadLocationPayload, resolveLocationCountries } from "@/lib/leadLocationPayload.mjs";
import { LEAD_COUNTRIES } from "@/lib/countries";

const GLOBAL = "Global (all countries)";

type Country = { name: string; code: string; geonameId: number };
type City = { name: string; geonameId: number; countryCode: string; adminCode1?: string; adminName1?: string };
type CityOption = { label: string; key: string; city: City; country: Country };

export type LeadLocationSelection = {
  countryCode: string;
  countryName: string;
  cityId?: number;
  cityName?: string;
};

export type LeadLocationPayload = {
  countries: string[];
  // Retained as an empty legacy field for existing API and n8n consumers.
  states: string[];
  cities: string[];
  locationSelections: LeadLocationSelection[];
};

export function LeadLocationPicker({ onChange, initialCountries = [], onPendingCityQueryChange }: { onChange: (value: LeadLocationPayload) => void; initialCountries?: string[]; onPendingCityQueryChange?: (query: string) => void }) {
  const [countries, setCountries] = useState<Country[]>([]);
  const [selectedCountries, setSelectedCountries] = useState<string[]>(initialCountries);
  const initialCountriesKey = initialCountries.join("\u0000");
  useEffect(() => setSelectedCountries(initialCountries), [initialCountriesKey]);
  const [citiesByCountry, setCitiesByCountry] = useState<Record<string, City[]>>({});
  const [selectedCities, setSelectedCities] = useState<string[]>([]);
  const [loadingCountries, setLoadingCountries] = useState(true);
  const [loadingCities, setLoadingCities] = useState(false);
  const [countryOptions, setCountryOptions] = useState<string[]>([GLOBAL, ...LEAD_COUNTRIES]);

  useEffect(() => {
    let current = true;
    resolveLocationCountries(
      async () => (await api.get("/locations/countries")).data,
      LEAD_COUNTRIES,
      GLOBAL,
    ).then((result) => {
      if (!current) return;
      setCountries(result.countries);
      setCountryOptions(result.options);
      if (!result.dynamicAvailable) {
        toast.warning("Dynamic states and cities are unavailable. Country targeting is still available.");
      }
    }).finally(() => {
      if (current) setLoadingCountries(false);
    });
    return () => { current = false; };
  }, []);

  const selectedCountryRows = useMemo(
    () => selectedCountries.flatMap((name) => countries.filter((country) => country.name === name)),
    [countries, selectedCountries],
  );

  useEffect(() => {
    let current = true;
    const countryCodes = selectedCountryRows.map((country) => country.code);
    if (!countryCodes.length) {
      setCitiesByCountry({});
      setSelectedCities([]);
      setLoadingCities(false);
      return () => { current = false; };
    }
    setLoadingCities(true);
    Promise.allSettled(selectedCountryRows.map(async (country) => {
      const { data } = await api.get("/locations/cities", { params: { countryCode: country.code } });
      return [country.code, data.cities || []] as const;
    })).then((rows) => {
      if (!current) return;
      const successfulRows = rows.flatMap((result) => result.status === "fulfilled" ? [result.value] : []);
      setCitiesByCountry(Object.fromEntries(successfulRows));
      if (successfulRows.length < selectedCountryRows.length) {
        toast.warning("Dynamic cities are unavailable for one or more selected countries.");
      }
    }).finally(() => {
      if (current) setLoadingCities(false);
    });
    return () => { current = false; };
  }, [selectedCountryRows]);

  const cityOptions: CityOption[] = useMemo(() => selectedCountryRows.flatMap((country) =>
    (citiesByCountry[country.code] || []).map((city) => ({
      label: `${city.name} · ${city.adminName1 ? `${city.adminName1}, ` : ""}${country.name}`,
      key: String(city.geonameId),
      city,
      country,
    }))), [citiesByCountry, selectedCountryRows]);
  const cityByLabel = useMemo(() => new Map(cityOptions.map((option) => [option.label, option])), [cityOptions]);

  useEffect(() => {
    const allowed = new Set(cityOptions.map((option) => option.label));
    setSelectedCities((current) => current.filter((label) => allowed.has(label)));
  }, [cityOptions]);

  useEffect(() => {
    onChange(buildLeadLocationPayload({
      selectedCountries,
      selectedCountryRows,
      selectedCities,
      cityOptions,
    }));
  }, [cityOptions, onChange, selectedCities, selectedCountries, selectedCountryRows]);

  const handleCountries = (values: string[]) => {
    const next = values.includes(GLOBAL) ? [GLOBAL] : values.filter((value) => value !== GLOBAL);
    setSelectedCountries(next);
    if (next.includes(GLOBAL)) {
      setSelectedCities([]);
    } else {
      const countryNames = new Set(next);
      setSelectedCities((current) => current.filter((label) => countryNames.has(cityByLabel.get(label)?.country.name || "")));
    }
  };

  return (
    <div className="grid gap-3 sm:grid-cols-2">
      <MultiSelectDropdown icon={Globe2} label="Countries" placeholder={loadingCountries ? "Loading countries..." : "Select countries or Global..."} options={countryOptions} value={selectedCountries} onChange={handleCountries} testId="leads-countries-select" />
      <div className="sm:col-span-2">
      <MultiSelectDropdown icon={MapPin} label="Cities" placeholder={loadingCities ? "Loading cities..." : selectedCountries.length ? "Type a city, then select a suggestion..." : "Select a country first..."} options={cityOptions.map((option) => option.label)} value={selectedCities} onChange={setSelectedCities} onQueryChange={onPendingCityQueryChange} testId="leads-cities-select" />
      </div>
      <p className="sm:col-span-2 text-[11px] text-muted">
        Location data from <a className="underline" href="https://www.geonames.org/" target="_blank" rel="noreferrer">GeoNames</a>.
      </p>
    </div>
  );
}
