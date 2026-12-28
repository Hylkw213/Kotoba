/** Pure keydown -> action mapping for the reader's global keyboard
 * shortcuts, kept framework-free (like `MediaElementEngine`/`Prefetcher`/
 * `Highlighter`) so it can be unit-tested by dispatching real
 * `KeyboardEvent`s against a plain `Document`/`EventTarget`, without
 * mounting React. `useKeyboardShortcuts.ts` is the thin React hook that
 * wires this to `PlayerContext`.
 *
 * Bindings:
 *   Space              play/pause
 *   ArrowLeft/Right    previous/next sentence
 *   j / l              skip back / forward by the skip setting (10-60 s)
 *   s                  say the sentence again slowly (a book in Learning)
 *   b                  bookmark the current sentence, or remove its bookmark
 *   Shift+b            hide / show the sidebar
 *   Shift+Arrow(L/R)   previous/next chapter
 *   ArrowUp/Down       speed +/- 0.1, Shift 0.05 (clamped, see `constants.ts`)
 *   ?                  toggle the shortcuts help overlay
 *   f                  toggle focus mode (text + player only)
 *   Escape             close the help overlay, else leave focus mode
 *                      (otherwise ignored)
 *
 * The letters do the same with Caps Lock on. Holding a key down repeats the
 * steps (sentences, chapters, skips, speed), never the switches.
 *
 * Ignored: any event whose target is an input/textarea/select/
 * contenteditable element, or held with ctrl/meta/alt (shift is fine —
 * it's part of the chapter-nav and "?" bindings themselves); ALL of the
 * above while a modal (engine/voice picker, export dialog — see
 * `lib/modalState.ts`) is open, so Space/arrows/"?" don't fire in the
 * background while one of those is up. Escape-to-close for those modals
 * is handled separately by `lib/useEscapeToClose.ts`, attached by the
 * modal itself — not by this module.
 */

import { isModalOpen } from "../ui/hooks/modalState";
import { SPEED_KEY_STEP, SPEED_STEP, clampSpeed } from "./constants";

export interface KeyboardShortcutActions {
  toggle: () => void;
  seekRelativeSentence: (dir: 1 | -1) => void;
  skip: (dir: 1 | -1) => void;
  bookmark: () => void;
  saySlowly: () => void;
  prevChapter: () => void;
  nextChapter: () => void;
  getSpeed: () => number;
  setSpeed: (speed: number) => void;
  toggleHelp: () => void;
  isHelpOpen: () => boolean;
  closeHelp: () => void;
  toggleFocus: () => void;
  isFocusMode: () => boolean;
  exitFocus: () => void;
  toggleSidebar: () => void;
}

function isEditableTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return true;
  // `isContentEditable` walks the same ancestor chain but isn't reliably
  // computed in jsdom (always `false` there even with the attribute set) —
  // check the attribute directly too so this behaves the same in tests and
  // in a real browser.
  return target.isContentEditable || target.closest('[contenteditable]:not([contenteditable="false"])') !== null;
}

export function handleShortcutKeydown(e: KeyboardEvent, actions: KeyboardShortcutActions): void {
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (isEditableTarget(e.target)) return;
  if (isModalOpen()) return;

  // Not `e.key` as it is: Caps Lock turns the letters' case around.
  const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  /** For what is on or off: held down, the key would flip it back and forth. */
  const once = (action: () => void) => {
    e.preventDefault();
    if (!e.repeat) action();
  };

  switch (key) {
    case "Escape":
      if (actions.isHelpOpen()) {
        e.preventDefault();
        actions.closeHelp();
      } else if (actions.isFocusMode()) {
        e.preventDefault();
        actions.exitFocus();
      }
      return;
    case "f":
      if (e.shiftKey) return;
      once(actions.toggleFocus);
      return;
    case "j":
      if (e.shiftKey) return;
      e.preventDefault();
      actions.skip(-1);
      return;
    case "l":
      if (e.shiftKey) return;
      e.preventDefault();
      actions.skip(1);
      return;
    case "s":
      if (e.shiftKey) return;
      once(actions.saySlowly);
      return;
    case "b": // Shift+b hides the sidebar (bookmarking took plain b)
      once(e.shiftKey ? actions.toggleSidebar : actions.bookmark);
      return;
    case "?":
      once(actions.toggleHelp);
      return;
    case " ":
    case "Spacebar": // old Firefox/IE value for Space, kept just in case
      once(actions.toggle);
      return;
    case "ArrowLeft":
      e.preventDefault();
      if (e.shiftKey) actions.prevChapter();
      else actions.seekRelativeSentence(-1);
      return;
    case "ArrowRight":
      e.preventDefault();
      if (e.shiftKey) actions.nextChapter();
      else actions.seekRelativeSentence(1);
      return;
    case "ArrowUp":
      e.preventDefault();
      actions.setSpeed(clampSpeed(actions.getSpeed() + (e.shiftKey ? SPEED_STEP : SPEED_KEY_STEP)));
      return;
    case "ArrowDown":
      e.preventDefault();
      actions.setSpeed(clampSpeed(actions.getSpeed() - (e.shiftKey ? SPEED_STEP : SPEED_KEY_STEP)));
      return;
    default:
      return;
  }
}

/** Attaches the shortcut handler to `target` (normally `document`) and
 * returns a cleanup function that removes it. */
export function attachKeyboardShortcuts(
  target: Pick<EventTarget, "addEventListener" | "removeEventListener">,
  actions: KeyboardShortcutActions,
): () => void {
  const listener = (e: Event) => handleShortcutKeydown(e as KeyboardEvent, actions);
  target.addEventListener("keydown", listener);
  return () => target.removeEventListener("keydown", listener);
}

/** Space outside the reader (the library, uploads, queue...): play/pause, as
 * in Spotify. Only Space: the arrows scroll those pages and the letter keys
 * act on the reader's text. Attached in the capture phase so it runs before
 * a focused control's own handler, and it leaves alone exactly what Space
 * should still do there: typing, a modal, and a control the user reached
 * with the keyboard (`:focus-visible`), which Space activates. A control
 * merely focused by a mouse click (a cover, a button) doesn't keep Space. */
export function handleLibrarySpaceKeydown(e: KeyboardEvent, toggle: () => void): void {
  if (e.key !== " " && e.key !== "Spacebar") return;
  if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey || e.repeat) return;
  if (isEditableTarget(e.target)) return;
  if (isModalOpen()) return;
  const t = e.target;
  if (t instanceof HTMLElement && t !== document.body && matchesFocusVisible(t)) return;
  e.preventDefault();
  e.stopPropagation();
  toggle();
}

function matchesFocusVisible(el: HTMLElement): boolean {
  try {
    return el.matches(":focus-visible");
  } catch {
    return false; // a selector engine without :focus-visible (older jsdom)
  }
}

export function attachLibrarySpace(target: Pick<EventTarget, "addEventListener" | "removeEventListener">, toggle: () => void): () => void {
  const listener = (e: Event) => handleLibrarySpaceKeydown(e as KeyboardEvent, toggle);
  target.addEventListener("keydown", listener, true);
  return () => target.removeEventListener("keydown", listener, true);
}
