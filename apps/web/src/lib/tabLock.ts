/** Cross-tab "only one tab plays this app's audio at a time" lock, via
 * `BroadcastChannel('player')`. Framework-free, like the `player/*`
 * classes — `PlayerContext` owns wiring it to the engine/doc.
 *
 * Without this, opening the reader in a second browser tab and pressing
 * play there lets both tabs' `MediaElementEngine`s run independently, each
 * with their own real `<audio>` element connected straight to the
 * speakers — i.e. the exact same "talking over itself" symptom as the
 * single-tab seek race (see `MediaElementEngine`'s "Seek generations"
 * docstring), just across tabs instead of across seeks, and nothing in a
 * single tab's own state can detect or prevent it.
 *
 * Each tab gets a random `tabId` for this page's lifetime. Whenever a tab
 * actually starts playing, it calls `announcePlay(docId)`, which
 * broadcasts `{type: "play", docId, tabId}` to every other tab on the
 * same origin. Every other tab's `onForcePause` fires in response — the
 * caller pauses itself; no special UI is needed, the existing
 * paused/"Ready to resume" state already covers it, and the position that
 * tab was at is left exactly where it paused (see the position-resync
 * half of this feature in `PlayerContext`'s `visibilitychange` handler,
 * which re-fetches the doc's saved position when a paused tab regains
 * focus so pressing play there resumes wherever the OTHER tab left off).
 *
 * `BroadcastChannel` isn't guaranteed to exist (older browsers, some test
 * runners) — construction degrades silently to a no-op lock (nothing is
 * broadcast, nothing is ever received) rather than throwing, so a browser
 * without it just loses the cross-tab guard, it doesn't lose the app.
 */

export interface PlayMessage {
  type: "play";
  docId: string;
  tabId: string;
}

export interface TabLockDeps {
  /** Called (with the doc id from the broadcast) whenever another tab
   * announces it started playing. The caller decides what "pause" means
   * (e.g. only if it's the same doc, or unconditionally). */
  onForcePause: (docId: string) => void;
  /** Defaults to `"player"`. Overridable for test isolation. */
  channelName?: string;
  /** Defaults to a random id. Overridable for deterministic tests. */
  tabId?: string;
  /** Injectable for environments/tests without a global `BroadcastChannel`. */
  BroadcastChannelImpl?: typeof BroadcastChannel;
}

function randomTabId(): string {
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
}

export class TabLock {
  private channel: BroadcastChannel | null = null;
  readonly tabId: string;

  constructor(private deps: TabLockDeps) {
    this.tabId = deps.tabId ?? randomTabId();
    const Impl =
      deps.BroadcastChannelImpl ??
      (typeof BroadcastChannel !== "undefined" ? BroadcastChannel : undefined);
    if (!Impl) return; // unsupported environment -- lock silently disabled
    try {
      const channel = new Impl(deps.channelName ?? "player");
      channel.onmessage = (evt: MessageEvent<PlayMessage>) => {
        const msg = evt.data;
        if (!msg || msg.type !== "play" || msg.tabId === this.tabId) return;
        this.deps.onForcePause(msg.docId);
      };
      this.channel = channel;
    } catch {
      this.channel = null;
    }
  }

  /** Call whenever this tab actually starts playing (a true `"playing"`
   * transition — not `"loading"/"buffering"/"seeking"`) so every other
   * tab pauses itself. A no-op if `BroadcastChannel` was unavailable. */
  announcePlay(docId: string): void {
    if (!this.channel) return;
    try {
      const msg: PlayMessage = { type: "play", docId, tabId: this.tabId };
      this.channel.postMessage(msg);
    } catch {
      // e.g. channel already closed racing a teardown -- not worth surfacing
    }
  }

  destroy(): void {
    if (this.channel) {
      this.channel.onmessage = null;
      try {
        this.channel.close();
      } catch {
        // ignore
      }
      this.channel = null;
    }
  }
}
