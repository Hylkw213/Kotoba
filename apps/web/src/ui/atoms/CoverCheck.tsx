import type { ButtonHTMLAttributes, InputHTMLAttributes } from "react";
import { cx } from "../cx";
import "./CoverCheck.css";

/** The round tick on a book cover while selecting books. `as`: a
 * "checkbox" (selecting), a "button" (start selecting with this book) or a
 * "mark" (decoration inside a card that is itself the button). The feature
 * places it on the cover. */
export function CoverCheck(
  props:
    | ({ as: "checkbox"; checked: boolean } & Omit<InputHTMLAttributes<HTMLInputElement>, "type">)
    | ({ as: "button" } & ButtonHTMLAttributes<HTMLButtonElement>)
    | { as: "mark"; checked?: boolean; className?: string; onClick?: (e: React.MouseEvent) => void },
) {
  if (props.as === "checkbox") {
    const { as: _as, className, ...rest } = props;
    return <input type="checkbox" className={cx("ui-cover-check", className)} {...rest} />;
  }
  if (props.as === "button") {
    const { as: _as, className, type = "button", ...rest } = props;
    return <button type={type} className={cx("ui-cover-check", className)} {...rest} />;
  }
  const { checked, className, onClick } = props;
  return (
    <span
      className={cx("ui-cover-check", checked && "ui-cover-check--checked", className)}
      aria-hidden="true"
      onClick={onClick}
    />
  );
}
