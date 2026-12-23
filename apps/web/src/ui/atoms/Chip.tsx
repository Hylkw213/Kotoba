import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import { cx } from "../cx";
import "./Chip.css";

type ChipProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  /** On: a filter that is applied, the tab that is shown. Sets
   * `aria-pressed`, or `aria-selected` when `role="tab"`. */
  selected?: boolean;
  /** A small number after the label (how many books, how many voices). */
  count?: ReactNode;
  /** Dashed outline: the chip that adds or manages, not a filter. */
  dashed?: boolean;
  children: ReactNode;
};

/** A rounded filter or choice: the library's shelves, a voice picker's
 * languages and engines. A row of them sits in a `role="group"`. */
export const Chip = forwardRef<HTMLButtonElement, ChipProps>(function Chip(
  { selected, count, dashed, className, children, type = "button", role, ...rest },
  ref,
) {
  const state =
    selected === undefined ? {} : role === "tab" ? { "aria-selected": selected } : { "aria-pressed": selected };
  return (
    <button
      ref={ref}
      type={type}
      role={role}
      {...state}
      className={cx("ui-chip", selected && "ui-chip--selected", dashed && "ui-chip--dashed", className)}
      {...rest}
    >
      {children}
      {count !== undefined && <span className="ui-chip-count">{count}</span>}
    </button>
  );
});
