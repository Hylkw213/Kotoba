import { useState } from "react";
import type { Document } from "../api/types";
import { normalizeForSearch } from "../lib/bookSearch";
import {
  collectionSelection,
  shelfCount,
  toggleShelf,
  type Shelf,
  type ShelfContext,
} from "../lib/collections";
import { useCollectionsStore } from "../store/collections";
import { CollectionsDialog } from "./CollectionsDialog";
import { Chip, Menu, MenuItem, MenuLabel, MenuSeparator, TextButton, useDropdown } from "../ui";

/** From this many collections their menu has a search field. */
const SEARCH_FROM = 8;

interface Props {
  docs: Document[];
  /** Queue and coverage, for Prepared. */
  context?: ShelfContext;
  value: readonly Shelf[];
  onChange: (on: Shelf[]) => void;
}

type Choice = { shelf: Shelf; name: string };

/** What is being read, what could be next, what is done. */
const STATUS: Choice[] = [
  { shelf: "in-progress", name: "In progress" },
  { shelf: "not-started", name: "Not started" },
  { shelf: "finished", name: "Finished" },
];
const PREPARED: Choice = { shelf: "prepared", name: "Prepared" };

/** The row above the library grid that says which books show: the reading
 * statuses, the collections in a menu whose button names what is on, and
 * Prepared. Any number can be on (`matchesShelves` says what that shows);
 * nothing on is every book. The counts are over `docs` within what else is
 * on, so they match the grid. */
export function LibraryFilters({ docs, context, value, onChange }: Props) {
  const collections = useCollectionsStore((s) => s.collections);
  const choices: Choice[] = collections.map((c) => ({ shelf: collectionSelection(c.id), name: c.name }));
  const [query, setQuery] = useState("");
  const [managing, setManaging] = useState(false);
  const menu = useDropdown({ onOpenChange: () => setQuery("") });
  const on = choices.filter((c) => value.includes(c.shelf));
  const q = normalizeForSearch(query.trim());
  const found = choices.filter((c) => !q || normalizeForSearch(c.name).includes(q));

  const chip = ({ shelf, name }: Choice) => {
    const count = shelfCount(docs, shelf, value, context);
    return (
      <Chip
        key={shelf}
        className="collection-chip"
        multiple
        empty={count === 0}
        selected={value.includes(shelf)}
        count={count}
        onClick={() => onChange(toggleShelf(value, shelf))}
      >
        {name}
      </Chip>
    );
  };

  return (
    <div className="collection-chips" role="group" aria-label="Filter books">
      {STATUS.map(chip)}
      <span className="collection-chips-sep" aria-hidden="true" />
      <span ref={menu.wrapRef}>
        <Chip
          ref={menu.triggerRef}
          className="collection-chip"
          multiple
          opens
          selected={on.length > 0}
          aria-label={on.length > 0 ? `Collections: ${on.map((c) => c.name).join(", ")}` : "Collections"}
          title={on.length > 1 ? on.map((c) => c.name).join(", ") : undefined}
          {...menu.triggerProps}
        >
          {on.length === 0 ? "Collections" : on.length === 1 ? on[0].name : `${on[0].name} +${on.length - 1}`}
        </Chip>
        {menu.open && (
          <Menu
            className="collection-menu"
            label="Collections"
            anchor={menu.triggerRef}
            onClose={menu.close}
            search={choices.length >= SEARCH_FROM ? { value: query, onChange: setQuery, placeholder: "Find a collection" } : undefined}
            footer={
              <>
                <MenuSeparator />
                <MenuItem
                  onSelect={() => {
                    menu.close(true);
                    setManaging(true);
                  }}
                >
                  {choices.length === 0 ? "New collection…" : "Manage collections…"}
                </MenuItem>
              </>
            }
          >
            {found.length === 0 && <MenuLabel>{choices.length === 0 ? "No collections yet" : "No collection with that name"}</MenuLabel>}
            {/* It stays open, to choose several. */}
            {found.map((c) => (
              <MenuItem
                key={c.shelf}
                multiple
                checked={value.includes(c.shelf)}
                trailing={shelfCount(docs, c.shelf, value, context)}
                onSelect={() => onChange(toggleShelf(value, c.shelf))}
              >
                {c.name}
              </MenuItem>
            ))}
          </Menu>
        )}
      </span>
      {chip(PREPARED)}
      {value.length > 0 && (
        <TextButton muted size="md" className="filter-clear" onClick={() => onChange([])}>
          Clear
        </TextButton>
      )}
      {managing && <CollectionsDialog onClose={() => setManaging(false)} />}
    </div>
  );
}
