import { useState } from "react";
import { useEscapeToClose } from "../lib/useEscapeToClose";
import { useCollectionsStore } from "../store/collections";
import { IconClose } from "./modalIcons";

/** "Add to collection…" for a multi-book selection: pick a collection (or
 * start a new one) and every selected book goes into it. The one-book
 * `AddToCollectionDialog` toggles membership per collection; with many books
 * the only sensible verb is "add". */
export function AddBooksToCollectionDialog({
  docIds,
  onClose,
  onDone,
}: {
  docIds: string[];
  onClose: () => void;
  onDone: (collectionName: string) => void;
}) {
  useEscapeToClose(onClose);
  const collections = useCollectionsStore((s) => s.collections);
  const [newName, setNewName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function addAll(collectionId: string, name: string): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      for (const id of docIds) await useCollectionsStore.getState().setMember(collectionId, id, true);
      onDone(name);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
      setBusy(false);
    }
  }

  const count = docIds.length;
  const noun = count === 1 ? "1 book" : `${count} books`;

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div
        className="modal collections-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="Add to collection"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header">
          <h2>Add to collection</h2>
          <button type="button" className="modal-close" aria-label="Close" onClick={onClose}>
            <IconClose />
          </button>
        </div>
        <div className="collections-body">
          <p className="collections-book">{noun}</p>
          {collections.length === 0 && <p className="collections-empty">No collections yet. Create one below.</p>}
          <ul className="collections-list">
            {collections.map((c) => (
              <li key={c.id} className="collections-row">
                <button
                  type="button"
                  className="collections-pick"
                  disabled={busy}
                  onClick={() => void addAll(c.id, c.name)}
                >
                  {c.name}
                </button>
              </li>
            ))}
          </ul>
          <form
            className="collections-new"
            onSubmit={(e) => {
              e.preventDefault();
              const name = newName.trim();
              if (!name || busy) return;
              setBusy(true);
              setError(null);
              void useCollectionsStore
                .getState()
                .create(name)
                .then((c) => addAll(c.id, c.name))
                .catch((err) => {
                  setError(err instanceof Error ? err.message : String(err));
                  setBusy(false);
                });
            }}
          >
            <input
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              placeholder="New collection"
              aria-label="New collection name"
            />
            <button type="submit" disabled={!newName.trim() || busy}>
              Create and add
            </button>
          </form>
          {error && <p className="collections-error" role="alert">{error}</p>}
        </div>
      </div>
    </div>
  );
}
