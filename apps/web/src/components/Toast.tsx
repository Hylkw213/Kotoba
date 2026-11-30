import { useEffect } from "react";

export interface ToastMessage {
  text: string;
  /** Optional single action ("View"). */
  action?: { label: string; onClick: () => void };
}

/** A quiet confirmation docked above the player bar: polite live region,
 * dismisses itself after `durationMs`. The region stays mounted (empty) so
 * screen readers announce the text when it appears. */
export function Toast({
  toast,
  onClose,
  durationMs = 6000,
}: {
  toast: ToastMessage | null;
  onClose: () => void;
  durationMs?: number;
}) {
  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(onClose, durationMs);
    return () => clearTimeout(t);
  }, [toast, onClose, durationMs]);

  return (
    <div className="toast-region" role="status" aria-live="polite">
      {toast && (
        <div className="toast">
          <span className="toast-text">{toast.text}</span>
          {toast.action && (
            <button
              type="button"
              className="toast-action"
              onClick={() => {
                toast.action!.onClick();
                onClose();
              }}
            >
              {toast.action.label}
            </button>
          )}
        </div>
      )}
    </div>
  );
}
