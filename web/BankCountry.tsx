import { Input } from "@dev-mainsequence/command-center-sdk/controls";
import { FieldPicker, FormField } from "./FormField";

const countryNames = new Intl.DisplayNames(["en"], { type: "region" });

export function BankCountry({ countries, country, disabled, onChange }: {
  countries: string[];
  country: string;
  disabled: boolean;
  onChange: (country: string) => void;
}) {
  if (!countries.length) {
    return <FormField label="Bank country" help="Enter the two-letter country code for the bank account." disabled={disabled}>
      <Input placeholder="e.g. AT" maxLength={2} value={country} onChange={event => onChange(event.target.value.toUpperCase())} />
    </FormField>;
  }
  const options = countries.map(value => ({ value, label: countryNames.of(value) ?? value }))
    .sort((left, right) => left.label.localeCompare(right.label));
  return <FormField label="Bank country" help="Choose the country where the bank account is held." disabled={disabled}>
    <FieldPicker ariaLabel="Bank country" value={country || null} onValueChange={onChange} options={options}
      placeholder="Choose a country" fullWidth searchable />
  </FormField>;
}
