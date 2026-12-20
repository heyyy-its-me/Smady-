import { Globe2 } from "lucide-react";
import { MultiSelectDropdown } from "@/components/smady/MultiSelectDropdown";
import { LEAD_COUNTRIES, LEAD_COUNTRY_SEARCH_ALIASES } from "@/lib/countries";

interface Props {
  countries: string[];
  onCountriesChange: (countries: string[]) => void;
  cityText: string;
  onCityChange: (text: string) => void;
}

export function LeadLocationPicker({ countries, onCountriesChange, cityText, onCityChange }: Props) {
  return (
    <div className="grid gap-3 sm:grid-cols-2">
      <MultiSelectDropdown
        icon={Globe2}
        label="Countries"
        placeholder="Select countries..."
        options={LEAD_COUNTRIES}
        searchAliases={LEAD_COUNTRY_SEARCH_ALIASES}
        value={countries}
        onChange={onCountriesChange}
        testId="leads-countries-select"
      />
      <label className="grid content-start gap-2 text-sm font-medium text-ink">
        Cities
        <input
          type="text"
          autoComplete="off"
          placeholder="Separate cities with commas"
          value={cityText}
          onChange={(event) => onCityChange(event.target.value)}
          data-testid="leads-cities-input"
          className="min-h-[44px] w-full rounded-xl border border-border bg-white px-3 py-2 font-normal focus:border-primary-500 focus:outline-none focus:ring-4 focus:ring-primary-500/10"
        />
      </label>
    </div>
  );
}
