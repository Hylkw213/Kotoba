/** Only on the dev server: `/?crash` crashes the app for real, to see the crash
 * screen. The worktree hub links to it. */
// Also with something after it: an address copied from a sentence ends in a full stop.
const wanted = import.meta.env.DEV && window.location.search.startsWith("?crash");
// Out of the address again, so the crash screen's Reload brings the app back.
if (wanted) window.history.replaceState(null, "", window.location.pathname + window.location.hash);

export function CrashOnPurpose(): null {
  if (wanted) throw new Error("Test crash from the worktree hub");
  return null;
}
