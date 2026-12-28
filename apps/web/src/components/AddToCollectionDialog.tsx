import { useState } from "react";
import type { Document } from "../api/types";
import { useCollectionsStore } from "../store/collections";
import { Checkbox } from "../ui";
import { CollectionsFrame, useRun } from "./CollectionsFrame";

/** "Add to collection…" (library card menu): a checkbox per collection;
 * a new one gets the book straight away. */
export function AddToCollectionDialog({ doc, onClose }: { doc: Document; onClose: () => void }) {
  const collections = useCollectionsStore((s) => s.collections);
  const member = new Set(doc.collection_ids ?? []);
  const running = useRun();
  // Optimistic checkbox state per collection while its request is in flight.
  const [optimistic, setOptimistic] = useState<Record<string, boolean>>({});

  async function toggle(collectionId: string, next: boolean): Promise<void> {
    if (collectionId in optimistic) return; // this item's request is still in flight
    setOptimistic((o) => ({ ...o, [collectionId]: next }));
    await running.run(() => useCollectionsStore.getState().setMember(collectionId, doc.id, next));
    // Success: the refreshed doc now carries the new membership. Failure:
    // dropping the override reverts the checkbox.
    setOptimistic((o) => {
      const { [collectionId]: _gone, ...rest } = o;
      return rest;
    });
  }

  return (
    <CollectionsFrame
      title="Add to collection"
      lead={doc.title}
      collections={collections}
      create={async (name) => {
        const c = await useCollectionsStore.getState().create(name);
        await useCollectionsStore.getState().setMember(c.id, doc.id, true);
      }}
      running={running}
      onClose={onClose}
    >
      {(c) => (
        <li key={c.id} className="collections-item">
          <label className="collections-check">
            <Checkbox
              checked={c.id in optimistic ? optimistic[c.id] : member.has(c.id)}
              disabled={c.id in optimistic}
              onChange={(on) => void toggle(c.id, on)}
            />
            <span className="collections-name">{c.name}</span>
          </label>
        </li>
      )}
    </CollectionsFrame>
  );
}
