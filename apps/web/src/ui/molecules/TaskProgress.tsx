import { Button } from "../atoms/Button";
import { ProgressBar } from "../atoms/ProgressBar";
import { cx } from "../cx";
import "./TaskProgress.css";

/** A long-running task: its bar, with what it is doing, how fast, the time
 * left and a Cancel under it. For just a bar, use <ProgressBar>. */

interface TaskProgressProps {
  /** Progress as a fraction from 0 to 1. */
  fraction: number;
  /** Optional main label (e.g., "Processing…" or "3 / 10 chunks"). */
  label?: string;
  /** Optional rate label (e.g., "4.3× realtime"). */
  rateLabel?: string;
  /** Optional estimated time remaining, in seconds. */
  etaS?: number;
  /** Optional stage name for aria-label. */
  stage?: string;
  /** If true, show an animated indeterminate bar instead of filling. */
  indeterminate?: boolean;
  /** Text above the bar instead of under it (a card that is one task). */
  textFirst?: boolean;
  /** Optional callback when user clicks cancel. */
  onCancel?: () => void;
}

export function TaskProgress({
  fraction,
  label,
  rateLabel,
  etaS,
  stage,
  indeterminate,
  textFirst,
  onCancel,
}: TaskProgressProps) {
  const percentage = Math.min(Math.max(Math.round(fraction * 100), 0), 100);

  let etaText = "";
  if (etaS != null && etaS > 0) {
    if (etaS < 60) {
      etaText = `~${Math.round(etaS)}s left`;
    } else {
      const minutes = Math.round(etaS / 60);
      etaText = `~${minutes} min left`;
    }
  }

  return (
    <div className={cx("ui-task-progress", textFirst && "ui-task-progress--text-first")}>
      <ProgressBar
        size="sm"
        value={indeterminate ? null : percentage}
        label={`${stage ? `${stage} progress` : "Progress"}: ${percentage}%`}
      />
      {(label || rateLabel || etaText || onCancel) && (
        <div className="ui-task-progress-info">
          {label && <span className="ui-task-progress-label">{label}</span>}
          {rateLabel && <span className="ui-task-progress-rate">{rateLabel}</span>}
          {etaText && <span className="ui-task-progress-eta">{etaText}</span>}
          {onCancel && (
            <Button
              size="sm"
              onClick={onCancel}
              aria-label="Cancel operation"
            >
              Cancel
            </Button>
          )}
        </div>
      )}
    </div>
  );
}
