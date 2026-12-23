import { forwardRef, type ButtonHTMLAttributes } from "react";
import { cx } from "../cx";
import "./RowButton.css";

/** A whole row or card that is one button: a search hit, a voice in a
 * list, a queued book. It brings no box of its own (the feature lays out
 * what is inside it); `highlight` gives it the list's hover and `active`
 * the selected background. */
export const RowButton = forwardRef<
  HTMLButtonElement,
  ButtonHTMLAttributes<HTMLButtonElement> & { highlight?: boolean; active?: boolean }
>(function RowButton({ highlight, active, className, type = "button", ...rest }, ref) {
  return (
    <button
      ref={ref}
      type={type}
      className={cx(
        "ui-row-button",
        highlight && "ui-row-button--highlight",
        active && "ui-row-button--active",
        className,
      )}
      {...rest}
    />
  );
});
