import type { ReactNode } from "react";
import { cx } from "../cx";
import { ButtonRow } from "./ButtonRow";
import "./ActionBar.css";

/** The bar that floats at the bottom of a page with what can be done with
 * the things picked on it: what is picked at the left, `lg` pill Buttons at
 * the right. It asks "Delete them?" in the same place (`asking`). */
export function ActionBar({
  label,
  asking,
  text,
  note,
  className,
  children,
}: {
  label: string;
  /** It is a question now, not a set of tools. */
  asking?: boolean;
  text: ReactNode;
  /** A quiet addition to the text ("3 already prepared"). */
  note?: ReactNode;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div className={cx("ui-action-bar", className)} role={asking ? "group" : "toolbar"} aria-label={label}>
      <span className={cx("ui-action-bar-text", asking && "ui-action-bar-text--asking")}>
        {text}
        {note && <span className="ui-action-bar-note"> · {note}</span>}
      </span>
      <ButtonRow>{children}</ButtonRow>
    </div>
  );
}
