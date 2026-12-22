import { forwardRef, type ButtonHTMLAttributes } from "react";
import { cx } from "../cx";
import "./Button.css";

export type ButtonVariant = "primary" | "secondary" | "danger";

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  /** primary: the one main action (filled). secondary: everything else
   * (outlined; filled on a settings card). danger: deletes something. */
  variant?: ButtonVariant;
  /** sm for buttons in a list row, md everywhere else. */
  size?: "sm" | "md";
};

/** The app's text button. Its look lives in Button.css only: a feature's
 * own class on it is for layout (margins, width) and tests, never colour,
 * border or size. */
export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { variant = "secondary", size = "md", className, type = "button", ...rest },
  ref,
) {
  return (
    <button
      ref={ref}
      type={type}
      className={cx("ui-button", `ui-button--${variant}`, size === "sm" && "ui-button--sm", className)}
      {...rest}
    />
  );
});
