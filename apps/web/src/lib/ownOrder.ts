/** `current` with the ids in `wanted` in that order, in the places those ids
 * had; the others (hidden by a filter) stay where they are. The api does the
 * same (`services/own_order.py`). */
export function reordered(current: readonly string[], wanted: readonly string[]): string[] {
  const known = new Set(current);
  const moved = [...new Set(wanted)].filter((id) => known.has(id));
  const places = new Set(moved);
  let next = 0;
  return current.map((id) => (places.has(id) ? moved[next++] : id));
}
