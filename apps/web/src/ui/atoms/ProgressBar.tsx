import type { HTMLAttributes } from "react";
import { cx } from "../cx";
import "./ProgressBar.css";

/** How far along something is, as a thin bar.
 * - `value` is 0–100; `null` means "busy, no idea how far" (a moving bar).
 * - `label` names it for screen readers. Leave it out only when the same
 *   number stands next to it as text: the bar is then hidden from them.
 * - `size`: `xs` 3px (under a cover, in a row), `sm` 4px (a dialog or
 *   panel), `md` 6px (the whole screen waits for it).
 * - `tone="current"` draws it in the text colour, for on top of a cover. */
export function ProgressBar({
  value,
  label,
  valueText,
  size = "xs",
  tone = "accent",
  className,
  ...rest
}: Omit<HTMLAttributes<HTMLDivElement>, "children" | "role"> & {
  value: number | null;
  label?: string;
  valueText?: string;
  size?: "xs" | "sm" | "md";
  tone?: "accent" | "current";
}) {
  const pct = value == null ? null : Math.min(100, Math.max(0, value));
  return (
    <div
      className={cx(
        "ui-progress-bar",
        `ui-progress-bar--${size}`,
        tone === "current" && "ui-progress-bar--current",
        pct == null && "ui-progress-bar--indeterminate",
        className,
      )}
      {...(label
        ? {
            role: "progressbar",
            "aria-label": label,
            "aria-valuemin": 0,
            "aria-valuemax": 100,
            "aria-valuenow": pct == null ? undefined : Math.round(pct),
            "aria-valuetext": valueText,
          }
        : { "aria-hidden": true })}
      {...rest}
    >
      {pct != null && <div className="ui-progress-bar-fill" style={{ width: `${pct}%` }} />}
    </div>
  );
}
