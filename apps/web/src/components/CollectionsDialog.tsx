import { useState, type ReactNode } from "react";
import type { Collection } from "../api/types";
import { moveTo, useDragReorder } from "../lib/dragReorder";
import { useCollectionsStore } from "../store/collections";
import { useReaderStore } from "../store/reader";
import { Button, Hint, IconButton, Menu, MenuItem, MenuSeparator, cx, useDropdown } from "../ui";
import { IconEllipsis } from "../ui/icons";
import { CollectionsFrame, NameRow, useRun } from "./CollectionsFrame";

/** "Collections" manage dialog. A row is a name and count, with what can be
 * done to it in its menu. Rows are dragged into order. Renaming and deleting
 * happen in the row; deleting a collection never deletes the books in it. */
export function CollectionsDialog({ onClose }: { onClose: () => void }) {
  const collections = useCollectionsStore((s) => s.collections);
  const st = useCollectionsStore.getState;
  const folders = useReaderStore((s) => s.settings?.collection_folders ?? false);
  const running = useRun();
  const { run, setError } = running;
  const [open, setOpen] = useState<{ id: string; what: "rename" | "delete" } | null>(null);
  /** The order that was just asked for, until the api has it. */
  const [asked, setAsked] = useState<string[] | null>(null);
  const ordered = asked
    ? [...collections].sort((a, b) => asked.indexOf(a.id) - asked.indexOf(b.id))
    : collections;

  const reorder = (ids: string[]) => {
    setAsked(ids);
    void run(() => st().reorder(ids)).then(() => setAsked((now) => (now === ids ? null : now)));
  };
  const drag = useDragReorder(ordered.map((c) => c.id), reorder, { ignore: "button, input, [role=menu]" });
  // Among search results a place in the list says nothing.
  const canMove = (searching: boolean) => !searching && ordered.length > 1;
  const move = (id: string, to: number) => {
    const ids = ordered.map((c) => c.id);
    reorder(moveTo(ids, ids.indexOf(id), to));
  };

  /** Back to the plain row, with the keyboard where it was. */
  const closeRow = (refocus = true) => {
    const id = open?.id;
    setOpen(null);
    setError(null);
    if (refocus) requestAnimationFrame(() => document.querySelector<HTMLElement>(`[data-collection-id="${id}"] button`)?.focus());
  };

  return (
    <CollectionsFrame
      title="Collections"
      collections={ordered}
      create={(name) => st().create(name)}
      running={running}
      editing={open != null}
      onStopEditing={closeRow}
      reordering={drag.dragging}
      onClose={onClose}
      foot={(searching) =>
        canMove(searching) && (
          <Hint>
            Drag to change the order.
            {folders && " A book in several collections has its file in the folder of the highest one, so this moves files."}
          </Hint>
        )
      }
    >
      {(c, searching) => {
        const editing = open?.id === c.id ? open.what : null;
        const at = ordered.indexOf(c);
        return (
          <li
            key={c.id}
            className={cx("collections-item", canMove(searching) && !open && "draggable")}
            data-collection-id={c.id}
            {...(canMove(searching) && !open ? drag.rowProps(c.id) : {})}
          >
            {editing === "rename" ? (
              <NameRow
                name={c.name}
                label={`Rename ${c.name}`}
                action="Save"
                onCancel={() => closeRow()}
                onSave={async (next) => {
                  if (next === c.name || (await run(() => st().rename(c.id, next)))) closeRow();
                }}
              />
            ) : editing === "delete" ? (
              <>
                <span className="collections-name">Delete “{c.name}”? Its books stay.</span>
                <Button size="sm" autoFocus onClick={() => closeRow()}>
                  Cancel
                </Button>
                <Button size="sm" variant="destructive" onClick={() => void run(() => st().remove(c.id)).then((ok) => ok && setOpen(null))}>
                  Delete
                </Button>
              </>
            ) : (
              <CollectionRow collection={c}>
                <MenuItem onSelect={() => setOpen({ id: c.id, what: "rename" })}>Rename</MenuItem>
                {canMove(searching) && (
                  <>
                    <MenuSeparator />
                    <MenuItem disabled={at === 0} onSelect={() => move(c.id, 0)}>
                      Move to top
                    </MenuItem>
                    <MenuItem disabled={at === 0} onSelect={() => move(c.id, at - 1)}>
                      Move up
                    </MenuItem>
                    <MenuItem disabled={at === ordered.length - 1} onSelect={() => move(c.id, at + 1)}>
                      Move down
                    </MenuItem>
                    <MenuItem disabled={at === ordered.length - 1} onSelect={() => move(c.id, ordered.length - 1)}>
                      Move to bottom
                    </MenuItem>
                  </>
                )}
                <MenuSeparator />
                <MenuItem danger onSelect={() => setOpen({ id: c.id, what: "delete" })}>
                  Delete
                </MenuItem>
              </CollectionRow>
            )}
          </li>
        );
      }}
    </CollectionsFrame>
  );
}

/** Name, count, and the menu with `children`: from ⋯ or a right-click. */
function CollectionRow({ collection: c, children }: { collection: Collection; children: ReactNode }) {
  const menu = useDropdown();
  return (
    <div
      className="collections-item-row"
      onContextMenu={(e) => {
        e.preventDefault();
        menu.setOpen(true);
      }}
    >
      <span className="collections-name" title={c.name}>
        {c.name}
      </span>
      <span className="collections-count" aria-label={`${c.book_count} ${c.book_count === 1 ? "book" : "books"}`}>
        {c.book_count}
      </span>
      <span ref={menu.wrapRef}>
        <IconButton ref={menu.triggerRef} size="sm" label={`Options for ${c.name}`} active={menu.open} {...menu.triggerProps}>
          <IconEllipsis />
        </IconButton>
        {menu.open && (
          <Menu label={`Options for ${c.name}`} anchor={menu.triggerRef} align="end" onClose={menu.close} onClick={() => menu.close(true)}>
            {children}
          </Menu>
        )}
      </span>
    </div>
  );
}
