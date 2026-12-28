import type { HTMLAttributes, ReactNode } from "react";
import { IconChevronRight } from "../icons";
import { cx } from "../cx";
import "./SectionTitle.css";

/** The heading above a group of things. `as` is the outline level, `size`
 * the look:
 * - `lg` 20px: a shelf on a page (Continue, Library).
 * - `md` 15px: a section in a page (Up next, an author's books).
 * - `sm` 14px: a card in Settings (default).
 * - `label` 13px muted: a list in a dialog or panel (Your exports).
 * `count` puts a quiet number after it. With `onToggle` the title is a button
 * that folds what is under it, `folded` or not. */
export function SectionTitle({
  as: Tag = "h3",
  size = "sm",
  count,
  folded = false,
  onToggle,
  className,
  children,
  ...rest
}: HTMLAttributes<HTMLHeadingElement> & {
  as?: "h2" | "h3" | "h4";
  size?: "lg" | "md" | "sm" | "label";
  count?: number;
  folded?: boolean;
  onToggle?: () => void;
  children?: ReactNode;
}) {
  const title = (
    <>
      {children}
      {count != null && (
        <>
          {" "}
          <span className="ui-section-title-count">{count}</span>
        </>
      )}
    </>
  );
  return (
    <Tag className={cx("ui-section-title", `ui-section-title--${size}`, className)} {...rest}>
      {onToggle ? (
        <button type="button" className="ui-section-title-toggle" aria-expanded={!folded} onClick={onToggle}>
          <IconChevronRight className="ui-section-title-chevron" />
          <span>{title}</span>
        </button>
      ) : (
        title
      )}
    </Tag>
  );
}
