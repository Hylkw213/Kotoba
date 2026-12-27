/** Pure, framework-free "N days ago"-style formatting for `Document.
 * created_at` in `Library.tsx`. Deliberately coarse (days/weeks/months/
 * years, no hours/minutes) — the library list doesn't need second-level
 * precision, just enough to tell same-named documents apart. */
export function formatRelativeDate(iso: string, now: Date = new Date()): string {
  const then = new Date(iso);
  if (Number.isNaN(then.getTime())) return "unknown date";

  const dayMs = 24 * 60 * 60 * 1000;
  // Days of the calendar: last night was yesterday, also this morning.
  // Rounded, as a day with a clock change is an hour shorter or longer.
  const midnight = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const diffDays = Math.round((midnight(now) - midnight(then)) / dayMs);

  if (diffDays <= 0) return "today";
  if (diffDays === 1) return "yesterday";
  if (diffDays < 7) return `${diffDays} days ago`;
  if (diffDays < 30) {
    const weeks = Math.floor(diffDays / 7);
    return weeks === 1 ? "1 week ago" : `${weeks} weeks ago`;
  }
  if (diffDays < 365) {
    const months = Math.floor(diffDays / 30);
    return months === 1 ? "1 month ago" : `${months} months ago`;
  }
  const years = Math.floor(diffDays / 365);
  return years === 1 ? "1 year ago" : `${years} years ago`;
}
