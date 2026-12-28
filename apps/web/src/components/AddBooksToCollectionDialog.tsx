import { useState } from "react";
import { useCollectionsStore } from "../store/collections";
import { RowButton } from "../ui";
import { CollectionsFrame, useRun } from "./CollectionsFrame";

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
  const collections = useCollectionsStore((s) => s.collections);
  const running = useRun();
  const [busy, setBusy] = useState(false);

  async function addAll(collectionId: string): Promise<void> {
    for (const id of docIds) await useCollectionsStore.getState().setMember(collectionId, id, true);
  }

  return (
    <CollectionsFrame
      title="Add to collection"
      lead={docIds.length === 1 ? "1 book" : `${docIds.length} books`}
      collections={collections}
      create={async (name) => {
        const c = await useCollectionsStore.getState().create(name);
        await addAll(c.id);
        onDone(c.name);
      }}
      running={running}
      onClose={onClose}
    >
      {(c) => (
        <li key={c.id}>
          <RowButton
            highlight
            className="collections-pick"
            disabled={busy}
            onClick={() => {
              setBusy(true);
              void running.run(() => addAll(c.id)).then((ok) => (ok ? onDone(c.name) : setBusy(false)));
            }}
          >
            {c.name}
          </RowButton>
        </li>
      )}
    </CollectionsFrame>
  );
}
