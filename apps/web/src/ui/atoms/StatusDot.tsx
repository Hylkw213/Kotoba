import { cx } from "../cx";
import "./StatusDot.css";

export type StatusTone = "ok" | "busy" | "error" | "off";

/** The small coloured dot before a name: is it working? Never the only
 * sign: the words next to it say the same. */
export function StatusDot({ tone = "off", className }: { tone?: StatusTone; className?: string }) {
  return <span className={cx("ui-status-dot", `ui-status-dot--${tone}`, className)} aria-hidden="true" />;
}
