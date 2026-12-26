import { forwardRef, type ButtonHTMLAttributes } from "react";
import { cx } from "../cx";
import "./TextButton.css";

/** Text you can click that should read as text, not as a button: a book's
 * title that opens it, a status line that opens the queue. Underlined on
 * hover. It carries no type size or weight of its own: those come from where
 * it sits (a title is a title). `truncate` cuts it to one line with "…". */
export const TextButton = forwardRef<
  HTMLButtonElement,
  ButtonHTMLAttributes<HTMLButtonElement> & { truncate?: boolean; muted?: boolean }
>(function TextButton({ truncate = false, muted = false, className, type = "button", ...rest }, ref) {
  return (
    <button
      ref={ref}
      type={type}
      className={cx("ui-text-button", truncate && "ui-text-button--truncate", muted && "ui-text-button--muted", className)}
      {...rest}
    />
  );
});
