import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import { IconCheck } from "../icons";
import { cx } from "../cx";

type MenuItemProps = Omit<ButtonHTMLAttributes<HTMLButtonElement>, "onSelect"> & {
  /** Runs on click (and Enter/Space). */
  onSelect?: () => void;
  /** An icon before the label. */
  icon?: ReactNode;
  /** A second, muted line under the label. */
  description?: ReactNode;
  /** One of a set to choose from: shows a check when chosen. */
  checked?: boolean;
  /** With `checked`: any number can be chosen, not one of the set. */
  multiple?: boolean;
  /** The one that's showing now (the current chapter). */
  current?: boolean;
  /** Something after the label, at the end of the row (a length, a hint). */
  trailing?: ReactNode;
  danger?: boolean;
  /** Greyed, but still a choice (a chapter the skip settings pass over). */
  muted?: boolean;
  /** Let a long label wrap onto a second line instead of cutting it off. */
  twoLines?: boolean;
};

/** One row in a <Menu>. */
export const MenuItem = forwardRef<HTMLButtonElement, MenuItemProps>(function MenuItem(
  { onSelect, onClick, icon, description, checked, multiple, current, trailing, danger, muted, twoLines, className, children, ...rest },
  ref,
) {
  const choice = checked !== undefined;
  return (
    <button
      ref={ref}
      type="button"
      role={choice ? (multiple ? "menuitemcheckbox" : "menuitemradio") : "menuitem"}
      aria-checked={choice ? checked : undefined}
      aria-current={current ? "true" : undefined}
      className={cx(
        "ui-menu-item",
        description != null && "ui-menu-item--described",
        danger && "ui-menu-item--danger",
        current && "ui-menu-item--current",
        muted && "ui-menu-item--muted",
        twoLines && "ui-menu-item--two-lines",
        className,
      )}
      onClick={(e) => {
        onClick?.(e);
        onSelect?.();
      }}
      {...rest}
    >
      {icon && (
        <span className="ui-menu-item-icon" aria-hidden="true">
          {icon}
        </span>
      )}
      <span className="ui-menu-item-text">
        <span className="ui-menu-item-label">{children}</span>
        {description != null && <span className="ui-menu-item-desc">{description}</span>}
      </span>
      {trailing != null && <span className="ui-menu-item-trailing">{trailing}</span>}
      {choice && (
        <span className="ui-menu-item-check" aria-hidden="true">
          {checked && <IconCheck />}
        </span>
      )}
    </button>
  );
});
