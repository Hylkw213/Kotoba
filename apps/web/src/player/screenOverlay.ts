/** Pushes "the sentence being read right now" to the desktop shell's
 * screen overlay (`window.kotobaDesktop.setOverlay`, see `lib/desktop.ts`)
 * -- framework-free, like `mediaSession.ts`; `hooks/useScreenOverlay.ts`
 * drives it from the stores.
 *
 * Only pushes on CHANGE (the bridge is an IPC hop plus a file write on the
 * other side): identical consecutive states are dropped. While the setting
 * is off nothing is sent at all, except one final hide if the overlay was
 * showing when it got turned off. */

import type { KotobaDesktopBridge, OverlayState } from "../lib/desktop";

export interface OverlayInput {
  /** The "Show text overlay on screen" preference. */
  enabled: boolean;
  /** Audio is actually being played (playing / buffering / seeking). */
  active: boolean;
  /** Plain text of the current sentence ("" if none). */
  text: string;
  /** Short label: the document title. */
  title: string;
  /** Plain text of the previous sentence ("" if none). */
  prev?: string;
  /** Word being spoken, as char offsets into the UNTRIMMED `text`
   * (null = unknown). */
  word?: { start: number; end: number } | null;
}

const HIDDEN: OverlayState = { visible: false, text: "", title: "", prev: "", wordStart: -1, wordEnd: -1 };

export class ScreenOverlayPublisher {
  private last: OverlayState | null = null;

  constructor(private readonly bridge: () => KotobaDesktopBridge | undefined) {}

  update(input: OverlayInput): void {
    const send = this.bridge()?.setOverlay;
    if (!send) return;
    const text = input.text.trim();
    const lead = input.text.length - input.text.trimStart().length;
    const visible = input.enabled && input.active && text !== "";
    if (!visible) {
      // Hide only if something was shown (never spam hides, never send
      // anything while the setting has always been off).
      if (this.last?.visible) this.push(send, { ...HIDDEN });
      return;
    }
    let wordStart = -1;
    let wordEnd = -1;
    if (input.word) {
      const a = input.word.start - lead;
      const b = input.word.end - lead;
      if (a >= 0 && b > a && b <= text.length) {
        wordStart = a;
        wordEnd = b;
      }
    }
    const next: OverlayState = {
      visible: true,
      text,
      title: input.title,
      prev: (input.prev ?? "").trim(),
      wordStart,
      wordEnd,
    };
    const l = this.last;
    if (
      l &&
      l.visible &&
      l.text === next.text &&
      l.title === next.title &&
      l.prev === next.prev &&
      l.wordStart === next.wordStart &&
      l.wordEnd === next.wordEnd
    ) {
      return;
    }
    this.push(send, next);
  }

  /** Doc closed / player torn down: hide if showing. */
  hide(): void {
    this.update({ enabled: false, active: false, text: "", title: "" });
  }

  private push(send: (s: OverlayState) => void, state: OverlayState): void {
    this.last = state;
    try {
      send(state);
    } catch {
      // an older/odd bridge must never break playback
    }
  }
}
