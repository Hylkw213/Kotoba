import { useId, type ReactNode } from "react";
import { cx } from "../cx";
import "./SegmentedControl.css";

export type SegmentedOption<T extends string> = {
  value: T;
  label: ReactNode;
  title?: string;
  disabled?: boolean;
};

/** A row of mutually exclusive choices in one track: M4B | MP3, a period,
 * Listen | Read & Listen.
 *
 * `kind="radio"` (default) is a setting: real radio inputs, so arrow keys
 * and screen readers work as usual. `kind="tabs"` switches what is shown
 * below it: buttons with `role="tab"`. */
export function SegmentedControl<T extends string>({
  label,
  labelledBy,
  value,
  options: given,
  onChange,
  disabled = false,
  size = "md",
  kind = "radio",
  fill = false,
  name,
  className,
}: {
  /** The group's accessible name, unless `labelledBy` points at one. */
  label?: string;
  labelledBy?: string;
  value: T;
  /** Each a `[value, label]` pair or a `SegmentedOption`. */
  options: ReadonlyArray<SegmentedOption<T> | readonly [T, ReactNode]>;
  onChange: (value: T) => void;
  disabled?: boolean;
  /** sm: inside a popover row (24px). md: everywhere else (28px). */
  size?: "sm" | "md";
  kind?: "radio" | "tabs";
  /** Fill the width with equal segments (speed presets). */
  fill?: boolean;
  /** The radios' name; one is made up when left out. */
  name?: string;
  className?: string;
}) {
  const autoName = useId();
  const options = given.map((o): SegmentedOption<T> =>
    Array.isArray(o) ? { value: o[0], label: o[1] } : (o as SegmentedOption<T>),
  );
  const groupClass = cx("ui-segmented", size === "sm" && "ui-segmented--sm", fill && "ui-segmented--fill", className);
  const optionClass = (o: SegmentedOption<T>) =>
    cx("ui-segmented-option", o.value === value && "ui-segmented-option--selected");

  if (kind === "tabs") {
    return (
      <div className={groupClass} role="tablist" aria-label={label} aria-labelledby={labelledBy}>
        {options.map((o) => (
          <button
            key={o.value}
            type="button"
            role="tab"
            aria-selected={o.value === value}
            title={o.title}
            disabled={disabled || o.disabled}
            className={optionClass(o)}
            onClick={() => onChange(o.value)}
          >
            {o.label}
          </button>
        ))}
      </div>
    );
  }
  return (
    <div className={groupClass} role="radiogroup" aria-label={label} aria-labelledby={labelledBy}>
      {options.map((o) => (
        <label key={o.value} className={optionClass(o)} title={o.title}>
          <input
            type="radio"
            name={name ?? autoName}
            value={o.value}
            checked={o.value === value}
            disabled={disabled || o.disabled}
            onChange={() => onChange(o.value)}
          />
          {o.label}
        </label>
      ))}
    </div>
  );
}
