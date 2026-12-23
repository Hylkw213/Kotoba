import { cx } from "../cx";
import "./ProgressRing.css";

/** How far something has got, as a ring that fills up clockwise from the
 * top. `doneCheck`: once full, a solid disc with a check instead. With
 * `label` it is an image with that name; without, it is decoration (the
 * text next to it says the same). */
export function ProgressRing({
  fraction,
  size = 16,
  doneCheck = false,
  label,
  className,
}: {
  /** 0 to 1. */
  fraction: number;
  size?: number;
  doneCheck?: boolean;
  label?: string;
  className?: string;
}) {
  const r = 6.25;
  const c = 2 * Math.PI * r;
  const f = Math.max(0, Math.min(1, fraction));
  const done = doneCheck && f >= 1;
  return (
    <svg
      className={cx("ui-progress-ring", done && "ui-progress-ring--done", className)}
      width={size}
      height={size}
      viewBox="0 0 16 16"
      role={label ? "img" : undefined}
      aria-label={label}
      aria-hidden={label ? undefined : true}
      focusable="false"
    >
      {done ? (
        <>
          <circle cx="8" cy="8" r="8" className="ui-progress-ring-disc" />
          <path d="M4.75 8.25l2.25 2.25 4.25-4.75" className="ui-progress-ring-check" />
        </>
      ) : (
        <>
          <circle cx="8" cy="8" r={r} className="ui-progress-ring-track" />
          <circle
            cx="8"
            cy="8"
            r={r}
            className="ui-progress-ring-fill"
            strokeDasharray={`${Math.max(0.02, f) * c} ${c}`}
            transform="rotate(-90 8 8)"
          />
        </>
      )}
    </svg>
  );
}
