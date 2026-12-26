import { useState, type ReactNode } from "react";
import type { Document } from "../api/types";
import { SMART_SHELVES, collectionSelection, matchesShelf, type ShelfContext, type ShelfSelection } from "../lib/collections";
import { useCollectionsStore } from "../store/collections";
import { CollectionsDialog } from "./CollectionsDialog";
import { Chip } from "../ui";
import { IconTranslation } from "../ui/icons";

/** Chip row above the library grid: All, the built-in smart shelves, then
 * Learning (once a book is learned with) and the user's collections, and a "Manage" button for the latter. Counts
 * are over `docs` (the books), so they match the grid. */
export function CollectionChips({
  docs,
  context,
  value,
  onChange,
}: {
  docs: Document[];
  /** Queue and coverage, for the Prepared chip. */
  context?: ShelfContext;
  value: ShelfSelection;
  onChange: (sel: ShelfSelection) => void;
}) {
  const collections = useCollectionsStore((s) => s.collections);
  const learning = docs.some((d) => d.learning);
  const [managing, setManaging] = useState(false);

  const chip = (sel: ShelfSelection, label: string, icon?: ReactNode) => {
    const count = docs.filter((d) => matchesShelf(d, sel, context)).length;
    return (
      <Chip
        key={sel ?? "all"}
        className="collection-chip"
        selected={value === sel}
        count={count}
        onClick={() => onChange(value === sel ? null : sel)}
      >
        {icon}
        {label}
      </Chip>
    );
  };

  return (
    <div className="collection-chips" role="group" aria-label="Collections">
      {chip(null, "All")}
      {SMART_SHELVES.map((s) => chip(s.id, s.label))}
      {(learning || collections.length > 0) && <span className="collection-chips-sep" aria-hidden="true" />}
      {learning && chip("learning", "Language learning", <IconTranslation />)}
      {collections.map((c) => chip(collectionSelection(c.id), c.name))}
      <Chip className="collection-chip manage" dashed onClick={() => setManaging(true)}>
        {collections.length ? "Manage" : "New collection"}
      </Chip>
      {managing && <CollectionsDialog onClose={() => setManaging(false)} />}
    </div>
  );
}
