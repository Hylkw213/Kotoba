/** Media Session integration -- framework-free, like `lib/tabLock.ts` and
 * the other `player/*` classes (`PlayerContext` owns wiring it to the
 * engine/doc/store). Lets OS/hardware media controls (Bluetooth headset
 * double-tap, a laptop's play/pause key, a phone's lock-screen widget,
 * `playerctl`/MPRIS on Linux) control this app's playback, and shows the
 * current chapter/document/voice in the OS's now-playing UI.
 *
 * The catch: **Chrome (and Firefox) will not expose a Media Session for a
 * page whose only audio comes from raw Web Audio API nodes**
 * (`AudioBufferSourceNode`s, as `player/AudioEngine.ts` schedules). A tab
 * is only treated as a "media session owner" once it actually calls
 * `play()` on a real `<audio>`/`<video>` element that's genuinely audible
 * -- `setActionHandler`/`metadata`/`playbackState` alone do nothing
 * without that, and (per the bug report this module's second revision
 * fixes) neither does a real element playing a few seconds of silence on
 * loop: Chrome ignores/deprioritizes media it can tell carries no actual
 * audio for owning MPRIS. So this module owns a hidden `<audio>` element
 * that plays `AudioEngine`'s ACTUAL output: `AudioEngine.getMediaStream()`
 * returns a `MediaStream` fed by a `MediaStreamAudioDestinationNode` the
 * engine's master gain node is routed to *instead of* `ctx.destination`
 * (see that file) -- `setStream()` below assigns it to this element's
 * `srcObject`. The tab is then playing real, audible content through a
 * real media element, which is what actually earns the OS media session;
 * volume/mute still work as before since they're applied upstream, in
 * `AudioEngine`'s gain node.
 *
 * The element's own `play`/`pause` are driven one-way, from
 * `setPlaybackState()`; nothing here ever listens to *its* `play`/`pause`
 * DOM events, so it can never feed back into the app's state machine.
 *
 * Every entry point is feature-detected (`"mediaSession" in navigator`,
 * `typeof MediaMetadata`, `typeof ms.setPositionState`, `"srcObject" in
 * el`) and every browser call is wrapped in try/catch -- browsers throw
 * for a variety of benign reasons (an unsupported action name, an
 * out-of-range `setPositionState` argument, `play()` before a user
 * gesture has unlocked audio), none of which should ever be surfaced as
 * an app error. Constructing/using this class in a non-browser
 * environment (SSR, a test runner without `jsdom`) is always a safe
 * no-op.
 */

export type MediaSessionPlaybackState = "playing" | "paused" | "none";

export interface MediaSessionMetadataInput {
  /** The chapter actually playing (or about to resume) -- see
   * `PlayerContext`'s metadata effect for how this is derived. */
  title: string;
  /** The document's title. */
  artist: string;
  /** `"<engine display name> · <voice name>"`, or `""` if not yet known. */
  album: string;
}

export interface MediaSessionPositionInput {
  /** Seconds. Must be > 0 -- pass `null` to `setPositionState` instead of
   * a zero/unknown duration. */
  duration: number;
  /** Seconds, `0 <= position <= duration`. */
  position: number;
  playbackRate: number;
}

export interface MediaSessionDeps {
  onPlay: () => void;
  onPause: () => void;
  onStop: () => void;
  /** Sidebar/hardware "previous" -- mapped to the previous CHAPTER, not a
   * sentence/chunk (there's no per-"track" granularity finer than a
   * chapter in this app's model). */
  onPreviousTrack: () => void;
  /** Same as `onPreviousTrack`, for "next". */
  onNextTrack: () => void;
  /** `offsetS` is `details.seekOffset` if the OS supplied one, else
   * `opts.seekOffsetS` (default `DEFAULT_SEEK_OFFSET_S`) -- always a
   * positive number of seconds to move backward. */
  onSeekBackward: (offsetS: number) => void;
  /** Same as `onSeekBackward`, forward. */
  onSeekForward: (offsetS: number) => void;
}

/** The only piece of `Navigator` this module touches -- declared narrowly
 * (rather than the full `Navigator` interface) so tests can pass a bare
 * `{mediaSession: fake}` object instead of satisfying dozens of unrelated
 * `Navigator` members. A real browser `Navigator` satisfies this
 * structurally with no extra work. */
export interface NavigatorWithMediaSession {
  mediaSession?: MinimalMediaSession;
}

export interface MediaSessionControllerOptions {
  /** Injectable for tests (a fake `{mediaSession: {...}}` object) and for
   * environments with no global `navigator`. Defaults to the global
   * `navigator` where one exists. */
  navigatorImpl?: NavigatorWithMediaSession;
  /** Injectable for tests. Defaults to the global `document` where one
   * exists -- used only to create/mount the hidden `<audio>` element that
   * plays `AudioEngine`'s real output (see the module docstring). */
  documentImpl?: Document;
  /** Default offset (seconds) for `seekbackward`/`seekforward` when the OS
   * doesn't supply `details.seekOffset` -- see the Media Session spec. */
  seekOffsetS?: number;
}

const DEFAULT_SEEK_OFFSET_S = 10;

/** Maps this app's richer `PlaybackState` (`store/audio.ts`) onto the
 * Media Session spec's three-value `playbackState` -- exported so
 * `PlayerContext` (and tests) don't have to re-derive the same mapping.
 * Mirrors `PlayerContext`'s own `isActivePlaybackState`: anything that
 * counts as "actively trying to play" there (playing/buffering/seeking/
 * loading) reports `"playing"` here too, so the OS's play/pause toggle
 * shows "pause" throughout a brief buffering stall rather than flickering.
 * `"idle"` (nothing primed yet) reports `"none"`; everything else
 * (paused/ready/ended) reports `"paused"`. */
export function toMediaSessionPlaybackState(
  s: "idle" | "loading" | "ready" | "playing" | "paused" | "buffering" | "seeking" | "ended",
): MediaSessionPlaybackState {
  if (s === "idle") return "none";
  if (s === "playing" || s === "buffering" || s === "seeking" || s === "loading") return "playing";
  return "paused";
}

/** Minimal shape of the subset of `MediaSession` this module uses --
 * declared locally (rather than relying on `lib.dom.d.ts`'s `MediaSession`
 * global, which some TS/lib configs don't include) so a fake object built
 * for tests only needs to satisfy this, not the full spec interface. */
export interface MinimalMediaSession {
  playbackState: MediaSessionPlaybackState;
  metadata: unknown;
  setActionHandler(action: string, handler: ((details: unknown) => void) | null): void;
  setPositionState?: (state?: MediaSessionPositionInput) => void;
}

export class MediaSessionController {
  private nav: NavigatorWithMediaSession | undefined;
  private doc: Document | undefined;
  private audioEl: HTMLAudioElement | null = null;
  private attached = false;
  /** The stream last handed to `setStream()` -- lets it skip reassigning
   * `audioEl.srcObject` (which can cause an audible hiccup/reload) when
   * called repeatedly with the same stream, as `PlayerContext` does on
   * every `AudioEngine` state transition. */
  private currentStream: MediaStream | null = null;

  constructor(
    private deps: MediaSessionDeps,
    private opts: MediaSessionControllerOptions = {},
  ) {
    this.nav =
      opts.navigatorImpl ?? (typeof navigator !== "undefined" ? (navigator as NavigatorWithMediaSession) : undefined);
    this.doc = opts.documentImpl ?? (typeof document !== "undefined" ? document : undefined);
  }

  private get mediaSession(): MinimalMediaSession | undefined {
    return this.nav?.mediaSession;
  }

  /** Registers action handlers and mounts the hidden `<audio>` element
   * that will play `AudioEngine`'s real output once `setStream()` gives it
   * one. Idempotent -- a second call is a no-op. Safe to call in any
   * environment; no-ops entirely where `"mediaSession" in navigator` is
   * false (or there's no `navigator` at all). */
  attach(): void {
    if (this.attached) return;
    const ms = this.mediaSession;
    if (!ms) return;
    this.attached = true;

    const seekOffsetDefault = this.opts.seekOffsetS ?? DEFAULT_SEEK_OFFSET_S;
    const handlers: Array<[string, (details: unknown) => void]> = [
      ["play", () => this.deps.onPlay()],
      ["pause", () => this.deps.onPause()],
      ["stop", () => this.deps.onStop()],
      ["previoustrack", () => this.deps.onPreviousTrack()],
      ["nexttrack", () => this.deps.onNextTrack()],
      [
        "seekbackward",
        (details) => this.deps.onSeekBackward(seekOffsetOf(details) ?? seekOffsetDefault),
      ],
      [
        "seekforward",
        (details) => this.deps.onSeekForward(seekOffsetOf(details) ?? seekOffsetDefault),
      ],
      // Deliberately no "seekto" handler: this app can only seek to chunk
      // boundaries (plus a within-chunk offset derived from word timings),
      // not to an arbitrary absolute time cheaply -- registering "seekto"
      // would tell the OS this app supports scrubbing to any point on a
      // slider, which it can't actually honor precisely.
    ];
    for (const [action, handler] of handlers) {
      try {
        ms.setActionHandler(action, handler);
      } catch {
        // Some browsers throw for action names they don't recognize
        // (older Firefox/Safari) -- registering the rest still matters.
      }
    }

    this.ensureAudioElement();
  }

  /** Clears every action handler, tears down the hidden `<audio>`
   * element, and resets metadata/playbackState. Safe to call even if
   * `attach()` was never called (or `mediaSession` was never available). */
  detach(): void {
    const ms = this.mediaSession;
    if (ms) {
      for (const action of ["play", "pause", "stop", "previoustrack", "nexttrack", "seekbackward", "seekforward"]) {
        try {
          ms.setActionHandler(action, null);
        } catch {
          // ignore -- see attach()'s try/catch
        }
      }
      try {
        ms.metadata = null;
      } catch {
        // ignore
      }
      try {
        ms.playbackState = "none";
      } catch {
        // ignore
      }
    }
    this.destroyAudioElement();
    this.attached = false;
  }

  /** Sets (or, with `null`, clears) the OS now-playing metadata. A no-op
   * if `mediaSession`/`MediaMetadata` aren't available. */
  setMetadata(meta: MediaSessionMetadataInput | null): void {
    const ms = this.mediaSession;
    if (!ms) return;
    try {
      if (meta === null) {
        ms.metadata = null;
        return;
      }
      const Ctor = typeof MediaMetadata !== "undefined" ? MediaMetadata : undefined;
      if (!Ctor) return;
      ms.metadata = new Ctor({ title: meta.title, artist: meta.artist, album: meta.album });
    } catch {
      // e.g. MediaMetadata constructor rejecting malformed input -- never
      // worth surfacing as an app error.
    }
  }

  /** Mirrors this app's playback state into `navigator.mediaSession.
   * playbackState` AND drives the hidden `<audio>` element's own
   * play/pause (see the module docstring for why the latter is required
   * for Chrome to expose a media session at all for a Web-Audio-only
   * page). Call on every `AudioEngine` state transition -- callers should
   * call `setStream()` first if the stream may have changed, so the
   * element has something real to play by the time this calls `play()`. */
  setPlaybackState(state: MediaSessionPlaybackState): void {
    const ms = this.mediaSession;
    if (!ms) return; // no Media Session support at all -- never mount/drive the audio element for nothing
    try {
      ms.playbackState = state;
    } catch {
      // ignore
    }
    if (state === "playing") {
      this.playAudioElement();
    } else {
      this.pauseAudioElement();
    }
  }

  /** Points the hidden `<audio>` element at `AudioEngine.getMediaStream()`
   * -- this is what actually makes the element play real, audible content
   * instead of nothing, which is what earns this tab the OS media session
   * in the first place (see the module docstring). A no-op if `stream` is
   * the same object already assigned (avoids an unnecessary
   * reload/hiccup); pass `null` when the engine has no context yet (e.g.
   * before the first `play()`, or after `destroy()`/a doc switch) to clear
   * it. Safe in any environment -- feature-detects `"srcObject" in
   * HTMLMediaElement` and swallows any assignment error. */
  setStream(stream: MediaStream | null): void {
    if (!this.mediaSession) return;
    if (stream === this.currentStream) return;
    this.currentStream = stream;
    this.ensureAudioElement();
    const el = this.audioEl;
    if (!el || !("srcObject" in el)) return;
    try {
      (el as HTMLMediaElement & { srcObject: MediaStream | null }).srcObject = stream;
    } catch {
      // e.g. an environment whose <audio> element accepts the property but
      // rejects this particular value -- not worth surfacing.
    }
  }

  /** Sets (or, with `null`, clears) the OS's position/duration/rate
   * display. `duration` must be `> 0` -- pass `null` instead of a
   * zero/unknown value (calling the real API with an invalid value
   * throws, which this method would otherwise have to swallow silently
   * anyway; better for callers to just not call it). A no-op if
   * `mediaSession.setPositionState` isn't supported (e.g. Firefox, at
   * time of writing). */
  setPositionState(state: MediaSessionPositionInput | null): void {
    const ms = this.mediaSession;
    if (!ms || typeof ms.setPositionState !== "function") return;
    try {
      if (state === null || state.duration <= 0) {
        ms.setPositionState();
        return;
      }
      ms.setPositionState({
        duration: state.duration,
        position: Math.min(Math.max(state.position, 0), state.duration),
        playbackRate: state.playbackRate,
      });
    } catch {
      // e.g. position momentarily > duration mid-update -- next call
      // corrects it, not worth surfacing.
    }
  }

  /** Creates and mounts the hidden `<audio>` element if it doesn't exist
   * yet. No `src`/`srcObject` is set here -- `setStream()` supplies that
   * once `AudioEngine`'s context (and therefore its `MediaStream`) exists. */
  private ensureAudioElement(): void {
    if (this.audioEl || !this.doc) return;
    try {
      const el = this.doc.createElement("audio");
      el.setAttribute("aria-hidden", "true");
      // Not `display: none` -- some engines pause/never-start playback on
      // display:none media elements. `position: fixed` + zero size + no
      // pointer events keeps it out of layout/visible/interactive without
      // that risk. It's an <audio> element either way, so there's no
      // visual box to hide in the first place.
      el.style.position = "fixed";
      el.style.width = "0";
      el.style.height = "0";
      el.style.opacity = "0";
      el.style.pointerEvents = "none";
      (this.doc.body ?? this.doc.documentElement)?.appendChild(el);
      this.audioEl = el;
    } catch {
      // e.g. a document with no body yet -- give up silently, the OS
      // integration just won't activate this time.
      this.audioEl = null;
    }
  }

  private destroyAudioElement(): void {
    const el = this.audioEl;
    if (!el) return;
    this.audioEl = null;
    this.currentStream = null;
    try {
      el.pause();
    } catch {
      // ignore
    }
    try {
      if ("srcObject" in el) (el as HTMLMediaElement & { srcObject: MediaStream | null }).srcObject = null;
    } catch {
      // ignore -- not critical to release eagerly
    }
    try {
      el.remove();
    } catch {
      // ignore
    }
  }

  private playAudioElement(): void {
    if (!this.audioEl) this.ensureAudioElement();
    const el = this.audioEl;
    if (!el) return;
    try {
      const p = el.play();
      // `play()` returns a Promise in real browsers; swallow rejection
      // (e.g. autoplay policy, no stream assigned yet, or jsdom's "not
      // implemented") -- this element drives OS integration only, never
      // load-bearing for the app's own state machine.
      if (p && typeof (p as Promise<void>).catch === "function") {
        (p as Promise<void>).catch(() => {});
      }
    } catch {
      // ignore
    }
  }

  private pauseAudioElement(): void {
    const el = this.audioEl;
    if (!el) return;
    try {
      el.pause();
    } catch {
      // ignore
    }
  }
}

/** `MediaSessionActionDetails.seekOffset`, read defensively since the
 * fake objects tests pass through `setActionHandler` (and, in principle,
 * a browser that doesn't populate it) may omit it. */
function seekOffsetOf(details: unknown): number | undefined {
  if (!details || typeof details !== "object") return undefined;
  const v = (details as { seekOffset?: unknown }).seekOffset;
  return typeof v === "number" && Number.isFinite(v) && v > 0 ? v : undefined;
}
