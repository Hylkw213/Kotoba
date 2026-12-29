import { MenuItem } from "../ui";

/** The menu rows that move something in a list the user puts in order: the
 * same as dragging it, for the keyboard. `cards` when it is a grid or a row
 * of books instead of rows under each other. */
export function MoveMenuItems({
  at,
  count,
  onMove,
  cards = false,
}: {
  /** Its place now. */
  at: number;
  count: number;
  onMove: (to: number) => void;
  cards?: boolean;
}) {
  const [first, before, after, last] = cards
    ? ["Move to the front", "Move earlier", "Move later", "Move to the end"]
    : ["Move to top", "Move up", "Move down", "Move to bottom"];
  return (
    <>
      <MenuItem disabled={at === 0} onSelect={() => onMove(0)}>
        {first}
      </MenuItem>
      <MenuItem disabled={at === 0} onSelect={() => onMove(at - 1)}>
        {before}
      </MenuItem>
      <MenuItem disabled={at === count - 1} onSelect={() => onMove(at + 1)}>
        {after}
      </MenuItem>
      <MenuItem disabled={at === count - 1} onSelect={() => onMove(count - 1)}>
        {last}
      </MenuItem>
    </>
  );
}
