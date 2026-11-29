import { useState } from "react";
import type { Document } from "../api/types";
import { useEscapeToClose } from "../lib/useEscapeToClose";
import { useCollectionsStore } from "../store/collections";
import { IconClose } from "./modalIcons";

/** "Add to collection…" (library card menu): a checkbox per collection and
 * a field to start a new one that the book goes straight into. */
export function AddToCollectionDialog({ doc, onClose }: { doc: Document; onClose: () => void }) {
  useEscapeToClose(onClose);
  const collections = useCollectionsStore((s) => s.collections);
  const member = new Set(doc.collection_ids ?? []);
  const [newName, setNewName] = useState("");
  const [error, setError] = useState<string | null>(null);
  // Optimistic checkbox state per collection while its request is in flight.
  const [optimistic, setOptimistic] = useState<Record<string, boolean>>({});

  async function toggle(collectionId: string, next: boolean): Promise<void> {
    if (collectionId in optimistic) return; // this item's request is still in flight
    setOptimistic((o) => ({ ...o, [collectionId]: next }));
    setError(null);
    try {
      await useCollectionsStore.getState().setMember(collectionId, doc.id, next);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      // Success: the refreshed doc now carries the new membership. Failure:
      // dropping the override reverts the checkbox.
      setOptimistic((o) => {
        const { [collectionId]: _gone, ...rest } = o;
        return rest;
      });
    }
  }

  async function run(fn: () => Promise<unknown>): Promise<void> {
    setError(null);
    try {
      await fn();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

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
          <p className="collections-book">{doc.title}</p>
          {collections.length === 0 && <p className="collections-empty">No collections yet. Create one below.</p>}
          <ul className="collections-list">
            {collections.map((c) => (
              <li key={c.id} className="collections-row">
                <label className="collections-check">
                  <input
                    type="checkbox"
                    checked={c.id in optimistic ? optimistic[c.id] : member.has(c.id)}
                    disabled={c.id in optimistic}
                    onChange={(e) => void toggle(c.id, e.target.checked)}
                  />
                  {c.name}
                </label>
              </li>
            ))}
          </ul>
          <form
            className="collections-new"
            onSubmit={(e) => {
              e.preventDefault();
              const name = newName.trim();
              if (!name) return;
              void run(async () => {
                const c = await useCollectionsStore.getState().create(name);
                await useCollectionsStore.getState().setMember(c.id, doc.id, true);
                setNewName("");
              });
            }}
          >
            <input
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              placeholder="New collection"
              aria-label="New collection name"
            />
            <button type="submit" disabled={!newName.trim()}>
              Create and add
            </button>
          </form>
          {error && <p className="collections-error" role="alert">{error}</p>}
        </div>
      </div>
    </div>
  );
}
