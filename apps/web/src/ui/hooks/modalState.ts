/** Tracks how many modal overlays (the engine/voice picker, the export
 * dialog — see `useEscapeToClose`) are currently mounted, via a
 * `data-modal-open` attribute on `document.body`.
 *
 * `player/keyboardShortcuts.ts` checks `isModalOpen()` to suppress the
 * global playback shortcuts (Space/arrows/`?`) while a modal is open —
 * without it, e.g. Space inside the export dialog both starts/stops
 * playback in the background AND (since it's not an editable target)
 * doesn't get caught by `isEditableTarget`.
 *
 * A counter rather than a plain boolean so two modals mounted at once
 * (doesn't happen today, but nothing stops it) doesn't have the first one
 * to unmount clear the flag while the second is still up.
 */

let openCount = 0;

export function openModal(): void {
  openCount += 1;
  document.body.setAttribute("data-modal-open", "true");
}

export function closeModal(): void {
  openCount = Math.max(0, openCount - 1);
  if (openCount === 0) document.body.removeAttribute("data-modal-open");
}

export function isModalOpen(): boolean {
  return document.body.hasAttribute("data-modal-open");
}
