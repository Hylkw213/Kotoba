import { Button } from "../ui";
/**
 * Reusable progress bar component for displaying long-running tasks.
 * Shows a horizontal bar with fill proportional to `fraction`, with optional
 * labels for current stage, rate, and estimated time remaining.
 */

interface ProgressBarProps {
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
  /** Optional callback when user clicks cancel. */
  onCancel?: () => void;
}

export function ProgressBar({
  fraction,
  label,
  rateLabel,
  etaS,
  stage,
  indeterminate,
  onCancel,
}: ProgressBarProps) {
  const percentage = Math.min(Math.max(Math.round(fraction * 100), 0), 100);
  const ariaLabel = stage
    ? `${stage} progress: ${percentage}%`
    : `Progress: ${percentage}%`;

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
    <div className="progress-bar-container">
      <div
        className={`progress-bar ${indeterminate ? "progress-bar-indeterminate" : ""}`}
        role="progressbar"
        aria-valuenow={percentage}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-label={ariaLabel}
      >
        {!indeterminate && (
          <div className="progress-bar-fill" style={{ width: `${percentage}%` }} />
        )}
      </div>
      {(label || rateLabel || etaText || onCancel) && (
        <div className="progress-bar-info">
          {label && <span className="progress-bar-label">{label}</span>}
          {rateLabel && <span className="progress-bar-rate">{rateLabel}</span>}
          {etaText && <span className="progress-bar-eta">{etaText}</span>}
          {onCancel && (
            <Button
              size="sm"
              className="progress-bar-cancel"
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
