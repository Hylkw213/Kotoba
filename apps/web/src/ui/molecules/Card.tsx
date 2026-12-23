import type { HTMLAttributes, ReactNode } from "react";
import { cx } from "../cx";
import "./Card.css";

/** A quiet filled box that holds things together. `rows` is for a list in a
 * card: every child is a row, with a hairline between them. */
export function Card({
  as: Tag = "div",
  rows,
  className,
  ...rest
}: HTMLAttributes<HTMLElement> & { as?: "div" | "ul" | "section"; rows?: boolean; children?: ReactNode }) {
  return <Tag className={cx("ui-card", rows && "ui-card--rows", className)} {...rest} />;
}
