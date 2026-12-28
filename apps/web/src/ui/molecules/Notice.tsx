import type { HTMLAttributes, ReactNode } from "react";
import { CloseButton } from "../atoms/IconButton";
import { StatusDot, type StatusTone } from "../atoms/StatusDot";
import { cx } from "../cx";
import "./Notice.css";

/** One line across the top of a page about something going on ("The voice
 * engine isn't answering"). It informs; what failed because of the user's
 * own click is an <ErrorText> next to that click.
 * - `status` puts a coloured dot before it.
 * - `floating` for one that lies over a text: solid, with an outline.
 * - `action` is a small Button; `onDismiss` adds the ✕ (say what it hides
 *   in `dismissLabel`). Both sit at the right end. */
export function Notice({
  status,
  floating,
  action,
  onDismiss,
  dismissLabel = "Dismiss",
  className,
  children,
  ...rest
}: HTMLAttributes<HTMLDivElement> & {
  status?: StatusTone;
  floating?: boolean;
  action?: ReactNode;
  onDismiss?: () => void;
  dismissLabel?: string;
  children: ReactNode;
}) {
  return (
    <div className={cx("ui-notice", floating && "ui-notice--floating", className)} {...rest}>
      {status && <StatusDot tone={status} />}
      <span className="ui-notice-text">{children}</span>
      {action}
      {onDismiss && <CloseButton label={dismissLabel} onClick={onDismiss} />}
    </div>
  );
}
