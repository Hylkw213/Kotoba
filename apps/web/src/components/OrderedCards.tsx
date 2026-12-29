import type { ReactNode } from "react";
import { useDragReorder } from "../lib/dragReorder";

type RowProps = ReturnType<ReturnType<typeof useDragReorder>["rowProps"]>;

/** The cards of one section of the library grid, which can be dragged into
 * order when `onReorder` is given. A component, so each section has its own
 * drag. */
export function OrderedCards({
  ids,
  onReorder,
  children,
}: {
  ids: string[];
  onReorder?: (ids: string[]) => void;
  /** Spread what it gets for a book on that book's card. */
  children: (dragProps: (id: string) => Partial<RowProps>) => ReactNode;
}) {
  const drag = useDragReorder(ids, (next) => onReorder?.(next), {
    layout: "grid",
    ignore: "button, input, .library-item-menu",
    disabled: !onReorder,
  });
  return <>{children((id) => (onReorder ? drag.rowProps(id) : {}))}</>;
}
