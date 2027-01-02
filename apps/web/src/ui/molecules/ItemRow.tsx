import type { HTMLAttributes, ReactNode } from "react";
import { RowButton } from "../atoms/RowButton";
import { TextButton } from "../atoms/TextButton";
import { cx } from "../cx";
import "./ItemRow.css";

type ItemTextProps = {
  title: ReactNode;
  /** The whole title, when it may be cut off. */
  tip?: string;
  /** Makes the title a button (it opens the book). */
  onOpen?: () => void;
  /** The quiet line under the title. */
  meta?: ReactNode;
  /** More under it: an error, a link. */
  children?: ReactNode;
};

/** A title over one quiet line, each cut to one line: what a list says about
 * one thing. On its own in a table's cell; in a list use <ItemRow>. */
export function ItemText({ title, tip, onOpen, meta, children, className }: ItemTextProps & { className?: string }) {
  return (
    <span className={cx("ui-item-text", className)}>
      <span className="ui-item-title" dir="auto" title={onOpen ? undefined : tip}>
        {onOpen ? (
          <TextButton truncate title={tip} onClick={onOpen}>
            {title}
          </TextButton>
        ) : (
          title
        )}
      </span>
      {meta && <span className="ui-item-meta">{meta}</span>}
      {children}
    </span>
  );
}

/** One thing in a list: its cover, a title over a quiet line, and what
 * belongs at the right end (`trailing`: a size, buttons).
 * - `roomy` is a page's main list: more height, an inset and a hover.
 * - `active` is the one that is open now.
 * - `onPick` makes the whole row one button (choosing from a list). */
export function ItemRow({
  as: Tag = "li",
  cover,
  title,
  tip,
  onOpen,
  meta,
  trailing,
  roomy,
  active,
  onPick,
  className,
  children,
  ...rest
}: Omit<HTMLAttributes<HTMLElement>, "title"> &
  ItemTextProps & {
    as?: "li" | "div";
    cover?: ReactNode;
    trailing?: ReactNode;
    roomy?: boolean;
    active?: boolean;
    onPick?: () => void;
  }) {
  const inside = (
    <>
      {cover}
      <ItemText title={title} tip={tip} onOpen={onOpen} meta={meta}>
        {children}
      </ItemText>
      {trailing}
    </>
  );
  if (onPick) {
    return (
      <RowButton highlight active={active} className={cx("ui-item-row ui-item-row--pick", className)} onClick={onPick}>
        {inside}
      </RowButton>
    );
  }
  return (
    <Tag className={cx("ui-item-row", roomy && "ui-item-row--roomy", active && "ui-item-row--active", className)} {...rest}>
      {inside}
    </Tag>
  );
}
