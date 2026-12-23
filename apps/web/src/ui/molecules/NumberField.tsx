import { useState } from "react";
import { TextInput } from "../atoms/Field";
import "./NumberField.css";

/** A number field that saves on blur or Enter, not per keystroke. */
export function NumberField({
  id,
  value,
  unit,
  min,
  max,
  step = 1,
  placeholder,
  ariaLabel,
  describedBy,
  disabled,
  invalid,
  parse,
  onCommit,
  onEdit,
}: {
  id: string;
  /** `null`: empty (shows the placeholder). */
  value: number | null;
  unit: string;
  min: number;
  max: number;
  step?: number;
  placeholder?: string;
  ariaLabel?: string;
  describedBy?: string;
  disabled?: boolean;
  invalid?: boolean;
  /** The typed text as a value; `undefined` refuses it. Default: a whole
   * number, moved into min-max. */
  parse?: (text: string) => number | null | undefined;
  onCommit: (value: number | null) => void;
  /** Typing started or went on (to clear an error). */
  onEdit?: () => void;
}) {
  // What is being typed; null when the field shows the saved value.
  const [draft, setDraft] = useState<string | null>(null);

  function commit(): void {
    if (draft == null) return;
    if (parse) {
      const parsed = parse(draft);
      if (parsed === undefined) return; // keep it, so it can be corrected
      setDraft(null);
      if (parsed !== value) onCommit(parsed);
      return;
    }
    setDraft(null);
    const n = Math.round(Number(draft));
    if (draft.trim() === "" || !Number.isFinite(n)) return;
    const clamped = Math.min(max, Math.max(min, n));
    if (clamped !== value) onCommit(clamped);
  }

  return (
    <span className="ui-number-field">
      <TextInput
        size="sm"
        id={id}
        type="number"
        min={min}
        max={max}
        step={step}
        placeholder={placeholder}
        aria-label={ariaLabel}
        aria-describedby={describedBy}
        aria-invalid={invalid}
        disabled={disabled}
        value={draft ?? (value == null ? "" : String(value))}
        onChange={(e) => {
          setDraft(e.target.value);
          onEdit?.();
        }}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === "Enter") e.currentTarget.blur();
        }}
      />
      <span className="ui-number-field-unit">{unit}</span>
    </span>
  );
}
