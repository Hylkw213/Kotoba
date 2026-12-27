import { Button } from "../ui";
/** The Library's selection-mode action bar: sticks to the bottom of the
 * library pane (so it sits above the docked player), says what is selected
 * and offers the one verb, Prepare, plus a few neighbours. No Done button:
 * selecting ends when the last book is unticked or on Escape (#337). */
export function SelectionBar({
  selected,
  skipped,
  preparable,
  confirming,
  confirmCount,
  onPrepare,
  onConfirm,
  onCancelConfirm,
  onAddToCollection,
  onMarkFinished,
  onMoveToAllBooks,
  onDelete,
  deleteQuestion,
  onConfirmDelete,
  onCancelDelete,
}: {
  /** Books selected. */
  selected: number;
  /** Of those, how many are already prepared or queued (Prepare skips them). */
  skipped: number;
  /** Books Prepare would add to the queue. */
  preparable: number;
  /** A large batch awaits confirmation. */
  confirming: boolean;
  /** How many books the awaited action covers. */
  confirmCount: number;
  onPrepare: () => void;
  onConfirm: () => void;
  onCancelConfirm: () => void;
  onAddToCollection: () => void;
  onMarkFinished: () => void;
  /** Only on the Uploads page. */
  onMoveToAllBooks?: () => void;
  onDelete: () => void;
  /** Delete awaits confirmation: what to ask. */
  deleteQuestion: string | null;
  onConfirmDelete: () => void;
  onCancelDelete: () => void;
}) {
  const none = selected === 0;

  if (deleteQuestion != null) {
    return (
      <div className="selection-bar selection-bar-confirm" role="group" aria-label="Confirm deleting">
        <p className="selection-bar-confirm-text">{deleteQuestion}</p>
        <div className="selection-bar-actions">
          <Button variant="destructive" size="lg" pill onClick={onConfirmDelete}>
            Delete
          </Button>
          <Button size="lg" pill className="selection-secondary" onClick={onCancelDelete}>
            Cancel
          </Button>
        </div>
      </div>
    );
  }

  if (confirming) {
    return (
      <div className="selection-bar selection-bar-confirm" role="group" aria-label="Confirm preparing">
        <p className="selection-bar-confirm-text">
          Preparing {confirmCount} books can take hours on this computer. Prepare them?
        </p>
        <div className="selection-bar-actions">
          <Button variant="primary" size="lg" pill className="selection-primary" onClick={onConfirm}>
            Prepare
          </Button>
          <Button size="lg" pill className="selection-secondary" onClick={onCancelConfirm}>
            Cancel
          </Button>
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
        <Button
          variant="primary"
          size="lg"
          pill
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
        </Button>
        {onMoveToAllBooks && (
          <Button size="lg" pill className="selection-secondary" disabled={none} onClick={onMoveToAllBooks}>
            Move to All books
          </Button>
        )}
        <Button size="lg" pill className="selection-secondary" disabled={none} onClick={onAddToCollection}>
          Add to collection…
        </Button>
        <Button size="lg" pill className="selection-secondary" disabled={none} onClick={onMarkFinished}>
          Mark as finished
        </Button>
        <Button variant="danger" size="lg" pill disabled={none} onClick={onDelete}>
          Delete
        </Button>
      </div>
    </div>
  );
}
