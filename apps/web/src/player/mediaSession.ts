/** Media Session integration -- framework-free, like `lib/tabLock.ts` and
 * the other `player/*` classes (`PlayerContext` owns wiring it to the
 * engine/doc/store). Lets OS/hardware media controls (Bluetooth headset
 * double-tap, a laptop's play/pause key, a phone's lock-screen widget,
 * `playerctl`/MPRIS on Linux) control this app's playback, and shows the
 * current chapter/document/voice in the OS's now-playing UI.
 *
 * M10.3: this module used to also own a hidden "anchor" `<audio>` element,
 * because **a browser will not expose a Media Session for a page whose only
 * audio comes from raw Web Audio API nodes** (`AudioBufferSourceNode`s, as
 * the old `player/AudioEngine.ts` scheduled) -- `setActionHandler`/
 * `metadata`/`playbackState` alone did nothing without a real `<audio>`/
 * `<video>` element genuinely playing genuinely non-silent media. Playback
 * now goes through `MediaElementEngine`'s own real `<audio>` element
 * instead (fed by `MediaSource`, for the native `playbackRate` stretcher --
 * see that file's module docstring), which already earns the session on
 * its own the moment it plays. This module no longer needs an element of
 * its own at all -- it's just a thin wrapper around
 * `navigator.mediaSession`'s metadata/position/action-handler surface.
 *
 * That also retires the two-routes-per-browser split this file used to
 * document at length (Firefox needing a real, non-`MediaStream` element;
 * Chrome-on-Android needing the real audio routed through a media element
 * to survive a screen lock): `MediaElementEngine`'s element is unconditionally
 * the real thing on every browser, so there is no longer a decision to make
 * or a workaround to carry (`needsMediaStreamRoute()`, `setStream()`,
 * `AudioEngine`'s `MediaStreamAudioDestinationNode` route are all gone --
 * see the M10 plan). One consequence worth knowing: the OS's playing/paused
 * state now follows the ELEMENT `MediaElementEngine` actually drives
 * (`element.play()`/`.pause()`, called directly from that class), not
 * anything in this file -- `setPlaybackState()` below still mirrors it into
 * `navigator.mediaSession.playbackState` for platforms that read the
 * property (Chrome), but has no element of its own to keep in sync.
 *
 * Every entry point is feature-detected (`"mediaSession" in navigator`,
 * `typeof MediaMetadata`, `typeof ms.setPositionState`) and every browser
 * call is wrapped in try/catch -- browsers throw for a variety of benign
 * reasons (an unsupported action name, an out-of-range `setPositionState`
 * argument), none of which should ever be surfaced as an app error.
 * Constructing/using this class in a non-browser environment (SSR, a test
 * runner without `jsdom`) is always a safe no-op -- degraded, never broken,
 * same standard as before.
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
  /** Default offset (seconds) for `seekbackward`/`seekforward` when the OS
   * doesn't supply `details.seekOffset` -- see the Media Session spec. */
  seekOffsetS?: number;
  /** Live per-direction defaults (read at event time, so a settings change
   * applies immediately); take precedence over `seekOffsetS`. */
  getSeekBackwardS?: () => number;
  getSeekForwardS?: () => number;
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
  private attached = false;

  constructor(
    private deps: MediaSessionDeps,
    private opts: MediaSessionControllerOptions = {},
  ) {
    this.nav =
      opts.navigatorImpl ?? (typeof navigator !== "undefined" ? (navigator as NavigatorWithMediaSession) : undefined);
  }

  private get mediaSession(): MinimalMediaSession | undefined {
    return this.nav?.mediaSession;
  }

  /** Registers action handlers. Idempotent -- a second call is a no-op.
   * Safe to call in any environment; no-ops entirely where
   * `"mediaSession" in navigator` is false (or there's no `navigator` at
   * all). */
  attach(): void {
    if (this.attached) return;
    const ms = this.mediaSession;
    if (!ms) return;
    this.attached = true;

    const fixedDefault = () => this.opts.seekOffsetS ?? DEFAULT_SEEK_OFFSET_S;
    const handlers: Array<[string, (details: unknown) => void]> = [
      ["play", () => this.deps.onPlay()],
      ["pause", () => this.deps.onPause()],
      ["stop", () => this.deps.onStop()],
      ["previoustrack", () => this.deps.onPreviousTrack()],
      ["nexttrack", () => this.deps.onNextTrack()],
      [
        "seekbackward",
        (details) => this.deps.onSeekBackward(seekOffsetOf(details) ?? this.opts.getSeekBackwardS?.() ?? fixedDefault()),
      ],
      [
        "seekforward",
        (details) => this.deps.onSeekForward(seekOffsetOf(details) ?? this.opts.getSeekForwardS?.() ?? fixedDefault()),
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
  }

  /** Clears every action handler and resets metadata/playbackState. Safe to
   * call even if `attach()` was never called (or `mediaSession` was never
   * available). */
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
   * playbackState`. M10.3: no element to drive here anymore -- the real
   * `<audio>` element (`MediaElementEngine`) is played/paused directly by
   * that class, which is what the OS actually reads playing-vs-paused off
   * on platforms that follow the element rather than this property
   * (Firefox). Call on every engine state transition regardless -- setting
   * the property is still what Chrome and others read. */
  setPlaybackState(state: MediaSessionPlaybackState): void {
    const ms = this.mediaSession;
    if (!ms) return; // no Media Session support at all
    try {
      ms.playbackState = state;
    } catch {
      // ignore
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
}

/** `MediaSessionActionDetails.seekOffset`, read defensively since the
 * fake objects tests pass through `setActionHandler` (and, in principle,
 * a browser that doesn't populate it) may omit it. */
function seekOffsetOf(details: unknown): number | undefined {
  if (!details || typeof details !== "object") return undefined;
  const v = (details as { seekOffset?: unknown }).seekOffset;
  return typeof v === "number" && Number.isFinite(v) && v > 0 ? v : undefined;
}
