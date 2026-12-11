import type { Country } from "../lib/api";

/** On/off chips for the countries Jarvis works in. At least one stays on. */
export default function CountryChips({ countries, value, onChange, label }: {
  countries: Country[]; value: string[]; onChange: (next: string[]) => void; label: string;
}) {
  return (
    <div className="day-chips" role="group" aria-label={label}>
      {countries.map((c) => {
        const on = value.includes(c.code);
        return (
          <button key={c.code} type="button" aria-pressed={on} className={`chip ${on ? "on" : ""}`}
            disabled={on && value.length === 1} title={on && value.length === 1 ? "Keep at least one country" : undefined}
            onClick={() => onChange(on ? value.filter((x) => x !== c.code) : countries.map((x) => x.code).filter((x) => x === c.code || value.includes(x)))}>
            {c.name}
          </button>
        );
      })}
    </div>
  );
}
