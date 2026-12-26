import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import { cx } from "../cx";
import "./NavItem.css";

type NavItemProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  icon?: ReactNode;
  /** The page or pane that is showing. Sets `aria-current="page"`, or
   * `aria-selected` when `role="tab"`. */
  selected?: boolean;
  /** A quiet count at the end of the row; 0 shows nothing. It is hidden from
   * screen readers: say what it counts in `aria-label`. */
  badge?: number;
  /** Placement only, e.g. on the icon where the row folds to one. */
  badgeClassName?: string;
  children: ReactNode;
};

/** A row in a side list of places: the app's sidebar, the settings
 * categories. Icon, then the label (and anything after it, a badge). */
export const NavItem = forwardRef<HTMLButtonElement, NavItemProps>(function NavItem(
  { icon, selected = false, badge = 0, badgeClassName, className, children, type = "button", role, ...rest },
  ref,
) {
  const state = role === "tab" ? { "aria-selected": selected } : { "aria-current": selected ? ("page" as const) : undefined };
  return (
    <button
      ref={ref}
      type={type}
      role={role}
      {...state}
      className={cx("ui-nav-item", selected && "ui-nav-item--selected", className)}
      {...rest}
    >
      {icon && (
        <span className="ui-nav-item-icon" aria-hidden="true">
          {icon}
        </span>
      )}
      {children}
      {badge > 0 && (
        <span className={cx("ui-nav-item-badge", badgeClassName)} aria-hidden="true">
          {badge}
        </span>
      )}
    </button>
  );
});
