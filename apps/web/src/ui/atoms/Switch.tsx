import { cx } from "../cx";
import "./Switch.css";

/** An on/off toggle. A real checkbox (`role="switch"`) underneath, so it
 * works with a `<label htmlFor>`, the keyboard and screen readers. */
export function Switch({
  id,
  checked,
  disabled,
  label,
  className,
  onChange,
}: {
  id?: string;
  checked: boolean;
  disabled?: boolean;
  /** Its name, when no `<label htmlFor={id}>` gives one. */
  label?: string;
  className?: string;
  onChange: (checked: boolean) => void;
}) {
  return (
    <span className={cx("ui-switch", className)}>
      <input
        id={id}
        type="checkbox"
        role="switch"
        aria-label={label}
        checked={checked}
        disabled={disabled}
        onChange={(e) => onChange(e.target.checked)}
      />
      <span className="ui-switch-track" aria-hidden="true" />
    </span>
  );
}
