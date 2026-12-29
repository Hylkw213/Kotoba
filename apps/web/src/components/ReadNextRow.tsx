import { useCallback, useState, type ReactNode } from "react";
import type { Document } from "../api/types";
import { moveTo, useDragReorder } from "../lib/dragReorder";
import { useReadNextStore } from "../store/readNext";
import { IconButton, Menu, MenuItem, MenuSeparator, useDropdown } from "../ui";
import { IconClose, IconEllipsis } from "../ui/icons";
import { BookRow, BookRowCard } from "./BookRow";
import type { HeaderSelection } from "./Library";
import { MoveMenuItems } from "./MoveMenuItems";
import { Toast, type ToastMessage } from "./Toast";

/** The Read next list, under Continue: drag a book (or use its menu) to put
 * it in order. Renders nothing when `hidden` or empty. `docs` are the books of
 * this page: the others on the list keep their place. */
export function ReadNextRow({
  docs,
  currentDocId,
  onSelect,
  hidden = false,
  selection,
}: {
  docs: Document[];
  currentDocId: string | null;
  onSelect: (docId: string) => void;
  hidden?: boolean;
  selection?: HeaderSelection;
}) {
  const listed = useReadNextStore((s) => s.ids);
  const { put, remove, reorder } = useReadNextStore.getState();
  const [toast, setToast] = useState<ToastMessage | null>(null);
  const closeToast = useCallback(() => setToast(null), []);
  const items = listed.map((id) => docs.find((d) => d.id === id)).filter((d) => d != null);
  const ids = items.map((d) => d.id);
  const drag = useDragReorder(ids, (next) => void reorder(next), {
    layout: "row",
    ignore: ".library-item-menu",
    disabled: selection?.selecting || ids.length < 2,
  });

  async function drop(doc: Document): Promise<void> {
    const at = listed.indexOf(doc.id);
    if (await remove(doc.id)) {
      setToast({ text: `Removed “${doc.title}” from Read next`, action: { label: "Undo", onClick: () => void put(doc.id, at) } });
    }
  }

  return (
    <>
      {!hidden && items.length > 0 && (
        <BookRow title="Read next" count={items.length} reordering={drag.dragging}>
          {items.map((doc, at) => (
            <div key={doc.id} className="continue-row-item read-next-item" {...drag.rowProps(doc.id)}>
              <BookRowCard
                className="read-next-card"
                doc={doc}
                active={doc.id === currentDocId}
                onSelect={onSelect}
                selection={selection}
                meta={doc.author ?? doc.format.toUpperCase()}
              />
              {!selection?.selecting && (
                <CardMenu title={doc.title}>
                  {items.length > 1 && (
                    <>
                      <MoveMenuItems cards at={at} count={items.length} onMove={(to) => void reorder(moveTo(ids, at, to))} />
                      <MenuSeparator />
                    </>
                  )}
                  <MenuItem icon={<IconClose />} onSelect={() => void drop(doc)}>
                    Remove from Read next
                  </MenuItem>
                </CardMenu>
              )}
            </div>
          ))}
        </BookRow>
      )}
      <Toast toast={toast} onClose={closeToast} />
    </>
  );
}

function CardMenu({ title, children }: { title: string; children: ReactNode }) {
  const menu = useDropdown();
  return (
    <span className="library-item-menu" ref={menu.wrapRef}>
      <IconButton
        ref={menu.triggerRef}
        variant="overlay"
        size="sm"
        className="library-item-menu-button"
        label={`Read next options for ${title}`}
        {...menu.triggerProps}
      >
        <IconEllipsis />
      </IconButton>
      {menu.open && (
        <Menu label={`Read next options for ${title}`} anchor={menu.triggerRef} align="end" onClose={menu.close} onClick={() => menu.close(true)}>
          {children}
        </Menu>
      )}
    </span>
  );
}
