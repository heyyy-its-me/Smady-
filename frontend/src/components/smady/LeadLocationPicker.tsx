import { useEffect, useMemo, useState } from "react";
import { Globe2, MapPin } from "lucide-react";
import { api } from "@/lib/api";
import { MultiSelectDropdown } from "@/components/smady/MultiSelectDropdown";
import { buildLeadLocationPayload, locationLookupError, resolveCityQueryCommit, resolveLocationCountries } from "@/lib/leadLocationPayload.mjs";
import { LEAD_COUNTRIES, LEAD_COUNTRY_RECORDS } from "@/lib/countries";

const GLOBAL = "Global (all countries)";

type Country = { name: string; code: string; geonameId: number };
type City = { name: string; geonameId?: number; countryCode: string; adminCode1?: string; adminName1?: string };
type CityOption = { label: string; key: string; city: City; country: Country; custom?: boolean };
const FALLBACK_COUNTRY_ROWS = LEAD_COUNTRY_RECORDS.map((country) => ({ ...country, geonameId: 0 }));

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
  const [customCities, setCustomCities] = useState<CityOption[]>([]);
  const [selectedCities, setSelectedCities] = useState<string[]>([]);
  const [cityQuery, setCityQuery] = useState("");
  const [loadingCountries, setLoadingCountries] = useState(true);
  const [loadingCities, setLoadingCities] = useState(false);
  const [countryWarning, setCountryWarning] = useState("");
  const [cityWarning, setCityWarning] = useState("");
  const [countryOptions, setCountryOptions] = useState<string[]>([GLOBAL, ...LEAD_COUNTRIES]);

  useEffect(() => {
    let current = true;
    resolveLocationCountries(
      async () => (await api.get("/locations/countries")).data,
      LEAD_COUNTRIES,
      GLOBAL,
      FALLBACK_COUNTRY_ROWS,
    ).then((result) => {
      if (!current) return;
      setCountries(result.countries);
      setCountryOptions(result.options);
      setCountryWarning(result.dynamicAvailable ? "" : `Country lookup failed (${result.error}); using the built-in country list.`);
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
    const query = cityQuery.trim();
    const timer = window.setTimeout(() => {
      Promise.allSettled(selectedCountryRows.map(async (country) => {
        const { data } = await api.get("/locations/cities", {
          params: { countryCode: country.code, q: query || undefined, maxRows: query ? 1000 : 200 },
        });
        return [country.code, data.cities || []] as const;
      })).then((rows) => {
        if (!current) return;
        const successfulRows = rows.flatMap((result) => result.status === "fulfilled" ? [result.value] : []);
        setCitiesByCountry((previous) => {
          const selectedCodes = new Set(countryCodes);
          const next = Object.fromEntries(Object.entries(previous).filter(([code]) => selectedCodes.has(code)));
          successfulRows.forEach(([code, cities]) => {
            const merged = new Map([...(next[code] || []), ...cities].map((city) => [String(city.geonameId), city]));
            next[code] = [...merged.values()];
          });
          return next;
        });
        const failedCountries = rows.flatMap((result, index) => result.status === "rejected"
          ? [`${selectedCountryRows[index].name} (${locationLookupError(result.reason)})`]
          : []);
        setCityWarning(failedCountries.length ? `City lookup failed for ${failedCountries.join(", ")}. Check your connection or sign in again.` : "");
      }).finally(() => {
        if (current) setLoadingCities(false);
      });
    }, query ? 250 : 0);
    return () => { current = false; window.clearTimeout(timer); };
  }, [cityQuery, selectedCountryRows]);

  const datasetCityOptions: CityOption[] = useMemo(() => selectedCountryRows.flatMap((country) =>
    (citiesByCountry[country.code] || []).map((city) => ({
      label: `${city.name} · ${city.adminName1 ? `${city.adminName1}, ` : ""}${country.name}`,
      key: String(city.geonameId),
      city,
      country,
    }))), [citiesByCountry, selectedCountryRows]);
  const customCitySuggestions: CityOption[] = useMemo(() => {
    const name = cityQuery.trim().replace(/,+$/, "").trim();
    if (!name || loadingCities) return [];
    return selectedCountryRows.flatMap((country) => {
      const alreadyPresent = [...datasetCityOptions, ...customCities].some((option) =>
        option.country.code === country.code && option.city.name.trim().toLocaleLowerCase() === name.toLocaleLowerCase()
      );
      if (alreadyPresent) return [];
      return [{
        label: `${name} · ${country.name}`,
        key: `custom:${country.code}:${name.toLocaleLowerCase()}`,
        city: { name, countryCode: country.code },
        country,
        custom: true,
      }];
    });
  }, [cityQuery, customCities, datasetCityOptions, loadingCities, selectedCountryRows]);
  const cityOptions = useMemo(() => {
    const byLabel = new Map<string, CityOption>();
    [...datasetCityOptions, ...customCities, ...customCitySuggestions].forEach((option) => byLabel.set(option.label, option));
    return [...byLabel.values()];
  }, [customCities, customCitySuggestions, datasetCityOptions]);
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

  const handleCityQueryChange = (query: string) => {
    setCityQuery(query);
    onPendingCityQueryChange?.(query);
  };

  const commitCityQuery = (query: string) => {
    const decision = resolveCityQueryCommit(query, cityOptions, selectedCountryRows, selectedCities);
    if (!decision.ok) {
      setCityWarning(decision.reason === "ambiguous"
        ? "More than one selected country has a city with that name. Choose the country-specific suggestion."
        : decision.reason === "choose-country"
          ? "Choose a country-specific city suggestion to keep its country association."
          : "Enter a city name before adding it.");
      return null;
    }
    if (decision.duplicate) return decision.label || null;
    if (decision.custom) setCustomCities((current) => current.some((option) => option.label === decision.option.label) ? current : [...current, decision.option]);
    setCityWarning("");
    return decision.option.label;
  };

  const handleSelectedCities = (values: string[]) => {
    const newlySelectedCustom = customCitySuggestions.filter((option) => values.includes(option.label));
    if (newlySelectedCustom.length) {
      setCustomCities((current) => {
        const next = new Map(current.map((option) => [option.label, option]));
        newlySelectedCustom.forEach((option) => next.set(option.label, option));
        return [...next.values()];
      });
    }
    setSelectedCities(values);
    setCityWarning("");
  };

  const handleCountries = (values: string[]) => {
    const next = values.includes(GLOBAL) ? [GLOBAL] : values.filter((value) => value !== GLOBAL);
    setSelectedCountries(next);
    if (next.includes(GLOBAL)) {
      setSelectedCities([]);
      setCitiesByCountry({});
      setCustomCities([]);
    } else {
      const countryNames = new Set(next);
      setSelectedCities((current) => current.filter((label) => countryNames.has(cityByLabel.get(label)?.country.name || "")));
      const countryCodes = new Set(countries.filter((country) => countryNames.has(country.name)).map((country) => country.code));
      setCitiesByCountry((current) => Object.fromEntries(Object.entries(current).filter(([code]) => countryCodes.has(code))));
      setCustomCities((current) => current.filter((option) => countryCodes.has(option.country.code)));
    }
  };

  return (
    <div className="grid gap-3 sm:grid-cols-2">
      <MultiSelectDropdown icon={Globe2} label="Countries" placeholder={loadingCountries ? "Loading countries..." : "Select countries or Global..."} options={countryOptions} value={selectedCountries} onChange={handleCountries} testId="leads-countries-select" />
      <div className="sm:col-span-2">
      <MultiSelectDropdown icon={MapPin} label="Cities" placeholder={loadingCities ? "Loading cities..." : selectedCountries.length && !selectedCountries.includes(GLOBAL) ? "Search and select a city..." : "Select a country first..."} options={cityOptions.map((option) => option.label)} value={selectedCities} onChange={handleSelectedCities} onQueryChange={handleCityQueryChange} onCommitQuery={commitCityQuery} disabled={!selectedCountries.length || selectedCountries.includes(GLOBAL)} testId="leads-cities-select" />
      </div>
      {(countryWarning || cityWarning) && <p className="sm:col-span-2 text-xs text-amber-700" role="status">{cityWarning || countryWarning}</p>}
      <p className="sm:col-span-2 text-[11px] text-muted">
        Location data from the local <a className="underline" href="https://www.geonames.org/" target="_blank" rel="noreferrer">GeoNames</a> snapshot.
      </p>
    </div>
  );
}
