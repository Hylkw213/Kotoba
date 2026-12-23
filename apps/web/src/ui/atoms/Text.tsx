import type { HTMLAttributes, LabelHTMLAttributes, ReactNode } from "react";
import { cx } from "../cx";
import "./Text.css";

type As = "p" | "div" | "span" | "ul" | "label";

/** Help text: the small muted line that explains a setting or a field.
 * `size="md"` for a hint that stands alone (a pairing screen). */
export function Hint({
  as: Tag = "p",
  size = "sm",
  className,
  ...rest
}: HTMLAttributes<HTMLElement> &
  Pick<LabelHTMLAttributes<HTMLLabelElement>, "htmlFor"> & { as?: As; size?: "sm" | "md"; children?: ReactNode }) {
  return <Tag className={cx("ui-hint", size === "md" && "ui-hint--md", className)} {...rest} />;
}

/** Why something failed: plain text behind a red dot. Announced (`role="alert"`)
 * unless the caller passes another role. */
export function ErrorText({
  as: Tag = "p",
  className,
  role = "alert",
  ...rest
}: HTMLAttributes<HTMLElement> & { as?: Exclude<As, "label">; children?: ReactNode }) {
  return <Tag role={role} className={cx("ui-error-text", className)} {...rest} />;
}
