import { ActionBar, Button } from "../ui";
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
  onReadNext,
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
  onReadNext: () => void;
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
      <ActionBar asking label="Confirm deleting" text={deleteQuestion}>
        <Button variant="destructive" size="lg" pill onClick={onConfirmDelete}>
          Delete
        </Button>
        <Button size="lg" pill onClick={onCancelDelete}>
          Cancel
        </Button>
      </ActionBar>
    );
  }

  if (confirming) {
    return (
      <ActionBar
        asking
        label="Confirm preparing"
        text={`Preparing ${confirmCount} books can take hours on this computer. Prepare them?`}
      >
        <Button variant="primary" size="lg" pill onClick={onConfirm}>
          Prepare
        </Button>
        <Button size="lg" pill onClick={onCancelConfirm}>
          Cancel
        </Button>
      </ActionBar>
    );
  }

  return (
    <ActionBar
      label="Selection actions"
      text={`${selected} selected`}
      note={skipped > 0 && `${skipped} already prepared or queued`}
    >
      <Button
        variant="primary"
        size="lg"
        pill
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
        <Button size="lg" pill disabled={none} onClick={onMoveToAllBooks}>
          Move to All books
        </Button>
      )}
      <Button size="lg" pill disabled={none} onClick={onAddToCollection}>
        Add to collection…
      </Button>
      <Button size="lg" pill disabled={none} onClick={onReadNext}>
        Read next
      </Button>
      <Button size="lg" pill disabled={none} onClick={onMarkFinished}>
        Mark as finished
      </Button>
      <Button variant="danger" size="lg" pill disabled={none} onClick={onDelete}>
        Delete
      </Button>
    </ActionBar>
  );
}
