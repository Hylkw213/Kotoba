import type { HTMLAttributes, ReactNode } from "react";
import { cx } from "../cx";
import "./Surface.css";

/** A piece of the page that is dark in both themes (the Queue's banner over
 * a cover). It changes the colour tokens for everything inside it, so the
 * parts in it need no "on dark" look of their own. A menu or popover opened
 * from it has the page's colours again. The background is the feature's. */
export function Surface({
  as: Tag = "div",
  dark,
  className,
  ...rest
}: HTMLAttributes<HTMLElement> & { as?: "div" | "section"; dark?: boolean; children?: ReactNode }) {
  return <Tag className={cx(dark && "ui-surface-dark", className)} {...rest} />;
}
