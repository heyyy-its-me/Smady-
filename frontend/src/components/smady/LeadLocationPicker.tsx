import { useEffect, useMemo, useState } from "react";
import { Globe2, MapPin } from "lucide-react";
import { api } from "@/lib/api";
import { MultiSelectDropdown } from "@/components/smady/MultiSelectDropdown";
import { toast } from "@/components/ui/sonner";
import { buildLeadLocationPayload, resolveLocationCountries } from "@/lib/leadLocationPayload.mjs";
import { LEAD_COUNTRIES } from "@/lib/countries";

const GLOBAL = "Global (all countries)";

type Country = { name: string; code: string; geonameId: number };
type Region = { name: string; code: string; geonameId: number; countryCode: string };
type City = { name: string; geonameId: number; countryCode: string; adminCode1: string };
type RegionOption = { label: string; key: string; region: Region; country: Country };
type CityOption = { label: string; key: string; city: City; region: Region; country: Country };

export type LeadLocationSelection = {
  countryCode: string;
  countryName: string;
  regionCode?: string;
  regionName?: string;
  cityId?: number;
  cityName?: string;
};

export type LeadLocationPayload = {
  countries: string[];
  states: string[];
  cities: string[];
  locationSelections: LeadLocationSelection[];
};

export function LeadLocationPicker({ onChange, initialCountries = [] }: { onChange: (value: LeadLocationPayload) => void; initialCountries?: string[] }) {
  const [countries, setCountries] = useState<Country[]>([]);
  const [selectedCountries, setSelectedCountries] = useState<string[]>(initialCountries);
  const initialCountriesKey = initialCountries.join("\u0000");
  useEffect(() => setSelectedCountries(initialCountries), [initialCountriesKey]);
  const [regionsByCountry, setRegionsByCountry] = useState<Record<string, Region[]>>({});
  const [selectedRegions, setSelectedRegions] = useState<string[]>([]);
  const [citiesByRegion, setCitiesByRegion] = useState<Record<string, City[]>>({});
  const [selectedCities, setSelectedCities] = useState<string[]>([]);
  const [loadingCountries, setLoadingCountries] = useState(true);
  const [loadingRegions, setLoadingRegions] = useState(false);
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
    const codes = selectedCountryRows.map((country) => country.code);
    if (!codes.length) {
      setRegionsByCountry({});
      return () => { current = false; };
    }
    setLoadingRegions(true);
    Promise.all(codes.map(async (countryCode) => {
      const { data } = await api.get("/locations/regions", { params: { countryCode } });
      return [countryCode, data.regions || []] as const;
    })).then((rows) => {
      if (current) setRegionsByCountry(Object.fromEntries(rows));
    }).catch(() => {
      if (current) toast.warning("Dynamic regions are unavailable for the selected country.");
    }).finally(() => {
      if (current) setLoadingRegions(false);
    });
    return () => { current = false; };
  }, [selectedCountryRows]);

  const regionOptions: RegionOption[] = useMemo(() => selectedCountryRows.flatMap((country) =>
    (regionsByCountry[country.code] || []).map((region) => ({
      label: `${region.name} · ${country.name}`,
      key: `${country.code}:${region.code}`,
      region,
      country,
    }))), [regionsByCountry, selectedCountryRows]);
  const regionByLabel = useMemo(() => new Map(regionOptions.map((option) => [option.label, option])), [regionOptions]);

  useEffect(() => {
    const allowed = new Set(regionOptions.map((option) => option.label));
    setSelectedRegions((current) => current.filter((label) => allowed.has(label)));
  }, [regionOptions]);

  useEffect(() => {
    let current = true;
    const selected = selectedRegions.flatMap((label) => {
      const option = regionByLabel.get(label);
      return option ? [option] : [];
    });
    if (!selected.length) {
      setCitiesByRegion({});
      return () => { current = false; };
    }
    setLoadingCities(true);
    Promise.all(selected.map(async (option) => {
      const { data } = await api.get("/locations/cities", {
        params: { countryCode: option.country.code, adminCode1: option.region.code },
      });
      return [option.key, data.cities || []] as const;
    })).then((rows) => {
      if (current) setCitiesByRegion(Object.fromEntries(rows));
    }).catch(() => {
      if (current) toast.warning("Dynamic cities are unavailable for the selected region.");
    }).finally(() => {
      if (current) setLoadingCities(false);
    });
    return () => { current = false; };
  }, [regionByLabel, selectedRegions]);

  const cityOptions: CityOption[] = useMemo(() => selectedRegions.flatMap((label) => {
    const regionOption = regionByLabel.get(label);
    if (!regionOption) return [];
    return (citiesByRegion[regionOption.key] || []).map((city) => ({
      label: `${city.name} · ${regionOption.region.name}, ${regionOption.country.name}`,
      key: String(city.geonameId),
      city,
      region: regionOption.region,
      country: regionOption.country,
    }));
  }), [citiesByRegion, regionByLabel, selectedRegions]);
  const cityByLabel = useMemo(() => new Map(cityOptions.map((option) => [option.label, option])), [cityOptions]);

  useEffect(() => {
    const allowed = new Set(cityOptions.map((option) => option.label));
    setSelectedCities((current) => current.filter((label) => allowed.has(label)));
  }, [cityOptions]);

  useEffect(() => {
    onChange(buildLeadLocationPayload({
      selectedCountries,
      selectedCountryRows,
      selectedRegions,
      regionOptions,
      selectedCities,
      cityOptions,
    }));
  }, [cityOptions, onChange, regionOptions, selectedCities, selectedCountries, selectedCountryRows, selectedRegions]);

  const handleCountries = (values: string[]) => {
    const next = values.includes(GLOBAL) ? [GLOBAL] : values.filter((value) => value !== GLOBAL);
    setSelectedCountries(next);
    if (next.includes(GLOBAL)) {
      setSelectedRegions([]);
      setSelectedCities([]);
    } else {
      const countryCodes = new Set(countries.filter((country) => next.includes(country.name)).map((country) => country.code));
      setSelectedRegions((current) => current.filter((label) => countryCodes.has(regionByLabel.get(label)?.country.code || "")));
      setSelectedCities((current) => current.filter((label) => countryCodes.has(cityByLabel.get(label)?.country.code || "")));
    }
  };

  return (
    <div className="grid gap-3 sm:grid-cols-2">
      <MultiSelectDropdown icon={Globe2} label="Countries" placeholder={loadingCountries ? "Loading countries..." : "Select countries or Global..."} options={countryOptions} value={selectedCountries} onChange={handleCountries} testId="leads-countries-select" />
      <MultiSelectDropdown icon={MapPin} label="State / Region" placeholder={loadingRegions ? "Loading regions..." : selectedCountries.length ? "Select states or regions..." : "Select a country first..."} options={regionOptions.map((option) => option.label)} value={selectedRegions} onChange={setSelectedRegions} testId="leads-regions-select" />
      <div className="sm:col-span-2">
        <MultiSelectDropdown icon={MapPin} label="Cities" placeholder={loadingCities ? "Loading cities..." : selectedRegions.length ? "Select cities..." : "Select a state or region first..."} options={cityOptions.map((option) => option.label)} value={selectedCities} onChange={setSelectedCities} testId="leads-cities-select" />
      </div>
      <p className="sm:col-span-2 text-[11px] text-muted">
        Location data from <a className="underline" href="https://www.geonames.org/" target="_blank" rel="noreferrer">GeoNames</a>.
      </p>
    </div>
  );
}
