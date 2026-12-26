import type { HTMLAttributes, ReactNode } from "react";
import { cx } from "../cx";
import "./EmptyState.css";

/** What stands where a list or a book would be: nothing here yet, still
 * loading, or it couldn't be shown.
 * - Only `children`: one muted line ("No exports yet.").
 * - `title` and `action`: a whole page's empty state, with the way out.
 * - `center`: in the middle of the pane (the reader).
 * Give `role="alert"` when it's a failure, `role="status"` while loading. */
export function EmptyState({
  title,
  action,
  center,
  className,
  children,
  ...rest
}: Omit<HTMLAttributes<HTMLDivElement>, "title"> & {
  title?: string;
  action?: ReactNode;
  center?: boolean;
  children?: ReactNode;
}) {
  const full = title != null || action != null;
  return (
    <div className={cx("ui-empty-state", full && "ui-empty-state--full", center && "ui-empty-state--center", className)} {...rest}>
      {title && <h2 className="ui-empty-state-title">{title}</h2>}
      {children && <p className="ui-empty-state-text">{children}</p>}
      {action && <div className="ui-empty-state-action">{action}</div>}
    </div>
  );
}
