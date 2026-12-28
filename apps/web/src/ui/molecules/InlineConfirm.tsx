import type { ReactNode } from "react";
import { Button } from "../atoms/Button";
import { cx } from "../cx";
import { ButtonRow } from "./ButtonRow";
import "./InlineConfirm.css";

/** "Are you sure?" in the place where it was asked, instead of a dialog.
 * - `row` (default): one line in a list row, small buttons.
 * - `block`: a longer text with its buttons under it. The main button is
 *   last there, as in a dialog.
 * The action is red unless `tone="normal"`: use that when nothing is lost. */
export function InlineConfirm({
  label,
  layout = "row",
  tone = "danger",
  confirmLabel,
  cancelLabel = "Cancel",
  onConfirm,
  onCancel,
  disabled,
  focusCancel,
  className,
  children,
}: {
  /** What is asked, for screen readers ("Delete audio for Emma"). */
  label: string;
  layout?: "row" | "block";
  tone?: "danger" | "normal";
  confirmLabel: ReactNode;
  cancelLabel?: ReactNode;
  onConfirm: () => void;
  onCancel: () => void;
  /** The action can't be chosen (yet). */
  disabled?: boolean;
  /** Put the keyboard on the way out when it opens. */
  focusCancel?: boolean;
  className?: string;
  children: ReactNode;
}) {
  const block = layout === "block";
  const size = block ? "md" : "sm";
  const confirm = (
    <Button
      variant={tone === "danger" ? "danger" : block ? "primary" : "secondary"}
      size={size}
      disabled={disabled}
      onClick={onConfirm}
      data-confirm="yes"
    >
      {confirmLabel}
    </Button>
  );
  const cancel = (
    <Button size={size} autoFocus={focusCancel} onClick={onCancel} data-confirm="no">
      {cancelLabel}
    </Button>
  );
  if (block) {
    return (
      <div role="alertdialog" aria-label={label} className={cx("ui-confirm ui-confirm--block", className)}>
        <div className="ui-confirm-text">{children}</div>
        <ButtonRow align="end">
          {cancel}
          {confirm}
        </ButtonRow>
      </div>
    );
  }
  return (
    <span role="alertdialog" aria-label={label} className={cx("ui-confirm", className)}>
      <span className="ui-confirm-text">{children}</span>
      {confirm}
      {cancel}
    </span>
  );
}
