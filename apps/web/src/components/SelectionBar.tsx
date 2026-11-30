import { useState } from "react";
import { IconEllipsis } from "./icons";

/** The Library's selection-mode action bar: sticks to the bottom of the
 * library pane (so it sits above the docked player), says what is selected
 * and offers the one verb, Prepare, plus a few neighbours. */
export function SelectionBar({
  selected,
  skipped,
  preparable,
  nextable,
  confirming,
  confirmCount,
  onPrepare,
  onPrepareNext,
  onConfirm,
  onCancelConfirm,
  onAddToCollection,
  onMarkFinished,
  onDone,
}: {
  /** Books selected. */
  selected: number;
  /** Of those, how many are already prepared or queued (Prepare skips them). */
  skipped: number;
  /** Books Prepare would add to the queue. */
  preparable: number;
  /** Books Prepare next would move to the front: everything not yet prepared,
   * including books that are already queued. */
  nextable: number;
  /** A large batch awaits confirmation. */
  confirming: boolean;
  /** How many books the awaited action covers. */
  confirmCount: number;
  onPrepare: () => void;
  onPrepareNext: () => void;
  onConfirm: () => void;
  onCancelConfirm: () => void;
  onAddToCollection: () => void;
  onMarkFinished: () => void;
  onDone: () => void;
}) {
  const [moreOpen, setMoreOpen] = useState(false);
  const none = selected === 0;

  if (confirming) {
    return (
      <div className="selection-bar selection-bar-confirm" role="group" aria-label="Confirm preparing">
        <p className="selection-bar-confirm-text">
          Preparing {confirmCount} books can take hours on this computer. Prepare them?
        </p>
        <div className="selection-bar-actions">
          <button type="button" className="selection-primary" onClick={onConfirm}>
            Prepare
          </button>
          <button type="button" className="selection-secondary" onClick={onCancelConfirm}>
            Cancel
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="selection-bar" role="toolbar" aria-label="Selection actions">
      <span className="selection-bar-count">
        {selected} selected
        {skipped > 0 && <span className="selection-bar-note"> · {skipped} already prepared or queued</span>}
      </span>
      <div className="selection-bar-actions">
        <button
          type="button"
          className="selection-primary"
          disabled={preparable === 0}
          onClick={onPrepare}
          title={
            !none && preparable === 0
              ? "Everything selected is already prepared or queued"
              : skipped > 0
                ? "Books that are already prepared or queued are skipped"
                : undefined
          }
        >
          {skipped > 0 && preparable > 0 ? `Prepare ${preparable}` : "Prepare"}
        </button>
        <div className={`selection-extra${moreOpen ? " open" : ""}`}>
          <button type="button" className="selection-secondary" disabled={nextable === 0} onClick={onPrepareNext}>
            Prepare next
          </button>
          <button type="button" className="selection-secondary" disabled={none} onClick={onAddToCollection}>
            Add to collection…
          </button>
          <button type="button" className="selection-secondary" disabled={none} onClick={onMarkFinished}>
            Mark as finished
          </button>
        </div>
        <button
          type="button"
          className="selection-secondary selection-more"
          aria-label="More actions"
          aria-expanded={moreOpen}
          onClick={() => setMoreOpen((o) => !o)}
        >
          <IconEllipsis />
        </button>
        <button type="button" className="selection-secondary selection-done" onClick={onDone}>
          Done
        </button>
      </div>
    </div>
  );
}
