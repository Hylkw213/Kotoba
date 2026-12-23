/** The building blocks of the Settings dialog: groups and rows. Its
 * controls are ui parts (`Switch`, `NumberField`, `Select` from ../ui). */
import { ErrorText, Hint } from "../ui";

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
        {description && <Hint className="settings-desc">{description}</Hint>}
        {status && (
          <p className="settings-status" id={status.id} role="status">
            {status.text}
          </p>
        )}
        {error && (
          <ErrorText className="settings-error">{error}</ErrorText>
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
