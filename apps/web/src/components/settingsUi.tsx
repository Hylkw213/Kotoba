/** The building blocks of the Settings dialog: groups, rows and controls. */
import { useState } from "react";

/** A labelled setting row: label + muted description on the left, control
 * on the right. */
export function SettingItem({
  label,
  description,
  htmlFor,
  status,
  error,
  children,
}: {
  label: string;
  description?: React.ReactNode;
  htmlFor?: string;
  /** A live line under the description (what the setting is doing now). */
  status?: { id: string; text: string };
  /** Why the last change to this setting didn't stick. */
  error?: string | null;
  children?: React.ReactNode;
}) {
  return (
    <div className="settings-item">
      <div className="settings-item-text">
        {htmlFor ? (
          <label className="settings-label" htmlFor={htmlFor}>
            {label}
          </label>
        ) : (
          <span className="settings-label">{label}</span>
        )}
        {description && <p className="settings-desc">{description}</p>}
        {status && (
          <p className="settings-status" id={status.id} role="status">
            {status.text}
          </p>
        )}
        {error && (
          <p className="settings-error" role="alert">
            {error}
          </p>
        )}
      </div>
      {children && <div className="settings-item-control">{children}</div>}
    </div>
  );
}

/** A titled card of rows. `note` says what the whole group applies to. */
export function SettingsGroup({
  title,
  note,
  id,
  children,
}: {
  title?: string;
  note?: string;
  id?: string;
  children: React.ReactNode;
}) {
  return (
    <section className="settings-group" id={id}>
      {title && <h4 className="settings-group-title">{title}</h4>}
      {note && <p className="settings-group-note">{note}</p>}
      <div className="settings-group-body">{children}</div>
    </section>
  );
}

export function Switch({
  id,
  checked,
  disabled,
  onChange,
}: {
  id: string;
  checked: boolean;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
}) {
  return (
    <span className="settings-switch">
      <input
        id={id}
        type="checkbox"
        role="switch"
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span className="settings-switch-track" aria-hidden="true" />
    </span>
  );
}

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
    <span className="settings-number">
      <input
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
      <span className="settings-number-unit">{unit}</span>
    </span>
  );
}
