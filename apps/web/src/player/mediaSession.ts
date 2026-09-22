/** Media Session integration -- framework-free, like `lib/tabLock.ts` and
 * the other `player/*` classes (`PlayerContext` owns wiring it to the
 * engine/doc/store). Lets OS/hardware media controls (Bluetooth headset
 * double-tap, a laptop's play/pause key, a phone's lock-screen widget,
 * `playerctl`/MPRIS on Linux) control this app's playback, and shows the
 * current chapter/document/voice in the OS's now-playing UI.
 *
 * The catch: **a browser will not expose a Media Session for a page whose
 * only audio comes from raw Web Audio API nodes** (`AudioBufferSourceNode`s,
 * as `player/AudioEngine.ts` schedules). `setActionHandler`/`metadata`/
 * `playbackState` alone do nothing. A page only becomes a media session
 * owner once a real `<audio>`/`<video>` element is genuinely playing
 * genuinely non-silent media. So this module owns a hidden "anchor"
 * `<audio>` element whose only job is to be that element, played and
 * paused in lockstep with the real (Web Audio) playback.
 *
 * ============================================================================
 * TWO BROWSERS, TWO GENUINELY DIFFERENT ANSWERS -- read this before changing
 * either routing branch. Do not "simplify" this back into one path.
 * ============================================================================
 *
 * What the anchor plays is load-bearing, and it is NOT the same answer on
 * every browser -- measured, not assumed, on two real targets:
 *
 * - **Firefox/Zen on Linux (measured via MPRIS on the session bus).** A
 *   `MediaStream`-backed element earns NO media session at all: routing
 *   `AudioEngine`'s real output through a `MediaStreamAudioDestinationNode`
 *   into this element left the app audibly playing with no OS integration
 *   whatsoever. What DOES earn one there is a real element playing a real
 *   (non-`MediaStream`, non-silent) audio resource -- see "the inaudible
 *   anchor clip" below. This was `dd4cd57`'s fix, and it must keep working.
 * - **Chrome on Android (M9 bug report from a real phone).** Locking the
 *   screen suspends the page's `AudioContext` outright -- `AudioEngine`
 *   connects straight to `ctx.destination`, so every scheduled source stops
 *   producing samples the instant the screen goes dark, regardless of
 *   whether the inaudible anchor element above is still technically
 *   "playing" (it keeps the SESSION alive, but the actual audio is already
 *   dead). What survives there is routing the REAL audio through a media
 *   element instead -- i.e. the exact `MediaStreamAudioDestinationNode`
 *   route that buys nothing on Firefox is precisely what Chrome-on-Android
 *   needs to keep the underlying `AudioContext` alive across a lock.
 *
 * These two facts are not reconcilable into one code path: the route that
 * fixes Chrome's locked-screen suspension is the same route that silently
 * loses Firefox's media session. `needsMediaStreamRoute()` below is the
 * per-browser decision between them, threaded into `AudioEngine` (which
 * route its master gain lands on -- see that file's `_ensureCtx()`) and
 * into this controller (whether the anchor plays a generated inaudible clip
 * or `AudioEngine`'s real output via `setStream()`). Whichever way that
 * decision is wrong for a given browser, the app must still play audibly --
 * see that function's docstring for exactly what degrades in each
 * direction.
 *
 * ---- The inaudible-anchor route (Firefox, and anything not detected as
 * needing the stream route) ----
 *
 * - **Not a `MediaStream`.** See above.
 * - **Not silence.** A real element looping true digital silence also gets
 *   no media session -- browsers measure whether rendered audio is
 *   actually audible. (This matches the note in the revision before last.)
 * - **Long enough.** Firefox accepted a 3s clip, but Chrome documents a
 *   ~5s minimum, so the generated clip is 15s, looped.
 *
 * What satisfies all three at once is a clip that is *digitally* loud but
 * *perceptually* inaudible: a 20 Hz sine at ~-34 dBFS, below what
 * headphones, laptop speakers and Bluetooth headsets meaningfully
 * reproduce. It's generated in-process as a WAV blob (`createAnchorObjectUrl`)
 * so there's no binary asset to ship, cache or keep in sync with the
 * service worker.
 *
 * ---- The MediaStream route (Chrome on Android, per `needsMediaStreamRoute()`) ----
 *
 * The anchor element plays `AudioEngine.getMediaStream()` -- the engine's
 * ACTUAL output, assigned via `setStream()` -- instead of the generated
 * clip. Whether this also earns a media session on Chrome is secondary to
 * why it exists: it is the thing that keeps the audio itself alive past a
 * screen lock. This is a restoration of the pre-`dd4cd57` routing
 * (`git log -p --follow` on this file has the original), now gated behind
 * the per-browser check instead of being the only path.
 *
 * Two consequences worth knowing when changing the inaudible-anchor route:
 *
 * - The OS's notion of playing/paused follows the **element**, not
 *   `navigator.mediaSession.playbackState` (Firefox reports MPRIS
 *   `PlaybackStatus` from the element and ignores the property). So
 *   `setPlaybackState()` must keep driving the element's own play/pause,
 *   or the OS's play/pause toggle sends the wrong action forever.
 * - Once earned, the session **survives the element being paused**
 *   (verified: MPRIS stays registered, `PlaybackStatus=Paused`, and a
 *   headset double-tap then delivers `play`). That's what makes
 *   resume-from-headset work, so the anchor is paused, never torn down,
 *   whenever playback stops.
 * - Known cosmetic wart, same root cause: Firefox also takes the track
 *   LENGTH from the element, so an OS now-playing widget with a scrubber
 *   shows the anchor clip's 15s looping rather than what
 *   `setPositionState()` reports. Chrome honors `setPositionState`, so
 *   this is Firefox-only, and it's display-only -- the transport controls
 *   themselves are correct. Lengthening `ANCHOR_SECONDS` trades blob size
 *   for a less obviously wrong scrubber if that ever matters.
 *
 * The element's own `play`/`pause` are driven one-way, from
 * `setPlaybackState()`; nothing here ever listens to *its* `play`/`pause`
 * DOM events, so it can never feed back into the app's state machine.
 *
 * Every entry point is feature-detected (`"mediaSession" in navigator`,
 * `typeof MediaMetadata`, `typeof ms.setPositionState`) and every browser
 * call is wrapped in try/catch -- browsers throw for a variety of benign
 * reasons (an unsupported action name, an out-of-range `setPositionState`
 * argument, `play()` before a user gesture has unlocked audio), none of
 * which should ever be surfaced as an app error. Constructing/using this
 * class in a non-browser environment (SSR, a test runner without `jsdom`)
 * is always a safe no-op.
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

/** The extra `Navigator` surface `needsMediaStreamRoute()` reads, layered
 * onto `NavigatorWithMediaSession` for the same reason that interface is
 * declared narrowly rather than as the full `Navigator` -- so a test can
 * pass a minimal fake instead of satisfying dozens of unrelated members. A
 * real browser `Navigator` satisfies this structurally with no extra work. */
export interface NavigatorForMediaRouting extends NavigatorWithMediaSession {
  /** User-Agent Client Hints. Chromium-only -- Firefox does not implement
   * `navigator.userAgentData` at all, so its mere PRESENCE already rules
   * out the one browser the MediaStream route must never touch. `.mobile`
   * is the browser's own structured boolean assertion, not a string this
   * module has to keep pace with as UA strings drift. */
  userAgentData?: { mobile?: boolean };
  /** Fallback signal for a Chromium release that predates Client Hints. */
  userAgent?: string;
}

/**
 * Decides which of the two routes above (see the module docstring's "TWO
 * BROWSERS, TWO GENUINELY DIFFERENT ANSWERS" section) `AudioEngine`
 * (`routeThroughMediaStream` option) and this controller (whether the
 * anchor plays a generated clip or `AudioEngine`'s real output) should use
 * for the running browser. `PlayerContext` calls this once per `AudioEngine`
 * construction and passes the answer to both places, so the two always
 * agree with each other for a given browser.
 *
 * No `navigator.mediaSession` support at all makes the question moot --
 * there is no session to earn or keep either way, so this always answers
 * `false` (the plain, maximally-compatible `ctx.destination` +
 * inaudible-anchor path) rather than pay the MediaStream route's extra
 * moving parts for nothing.
 *
 * Signal, in priority order, both deliberately narrow (a capability check
 * where the platform offers an honest one, a tightly-scoped UA string match
 * where it doesn't -- never a bare substring that could also catch a
 * browser this hasn't been measured against):
 *
 * 1. `navigator.userAgentData.mobile` -- see `NavigatorForMediaRouting`'s
 *    docstring. Any Chromium browser reporting `mobile: true` is routed
 *    this way, not only Chrome by brand string: Chrome-on-Android is the
 *    measured/reported case (this module's whole reason for existing), but
 *    the underlying problem -- Chrome suspending the page's `AudioContext`
 *    across a screen lock unless real audio flows through a media element
 *    -- is a Chromium/Android platform behavior, not something specific to
 *    Google's own build.
 * 2. `navigator.userAgent`, narrowly: `Android` AND `Chrome/` both present.
 *    Covers Chromium releases old enough to predate Client Hints.
 *    Deliberately NOT a bare `Mobile`/`Android` substring check, which
 *    would also catch Firefox for Android -- a real browser this route has
 *    not been measured against, so it stays on the default (Firefox
 *    desktop-proven) path rather than being guessed into the untested one.
 *
 * Wrong in either direction degrades, never breaks, playback -- this
 * module's and `AudioEngine.ts`'s existing standard:
 *
 * - **False positive** (routes a browser through MediaStream that didn't
 *   need it): if that browser turns out to withhold a media session for a
 *   MediaStream-backed element the way Firefox does, the app loses the OS
 *   integration but keeps playing audibly -- measured true of Firefox
 *   already (see the module docstring), and the same element/`play()`
 *   mechanics apply regardless of what's feeding the stream.
 * - **False negative** (a browser that needed the MediaStream route to
 *   survive a locked screen doesn't get it): that one browser keeps
 *   today's M9 bug -- audio stops when the screen locks. Unpleasant, but a
 *   regression to a previously-known state for that browser, not a new or
 *   silent failure, and every OTHER browser (importantly, the
 *   Firefox-desktop path this was tuned against) is unaffected.
 *
 * Genuinely unverifiable from a laptop or in headless Chromium: whether
 * Chrome-on-Android actually keeps the `AudioContext` alive across a real
 * screen lock once routed this way. That has to be confirmed on a real
 * phone with the screen actually turned off -- see the M9 report this
 * module change is answering.
 */
export function needsMediaStreamRoute(nav: NavigatorForMediaRouting | undefined): boolean {
  if (!nav?.mediaSession) return false;
  const uaData = nav.userAgentData;
  if (uaData && typeof uaData.mobile === "boolean") return uaData.mobile;
  const ua = nav.userAgent ?? "";
  return /Android/.test(ua) && /Chrome\//.test(ua);
}

export interface MediaSessionControllerOptions {
  /** Injectable for tests (a fake `{mediaSession: {...}}` object) and for
   * environments with no global `navigator`. Defaults to the global
   * `navigator` where one exists. Also the input to `needsMediaStreamRoute()`
   * (read once, in the constructor) -- a test that wants the MediaStream
   * route exercised passes `userAgentData`/`userAgent` here. */
  navigatorImpl?: NavigatorForMediaRouting;
  /** Injectable for tests. Defaults to the global `document` where one
   * exists -- used only to create/mount the hidden anchor `<audio>`
   * element (see the module docstring). */
  documentImpl?: Document;
  /** Source for the anchor element's clip. Defaults to
   * `createAnchorObjectUrl` (a generated WAV blob URL); tests inject a
   * stub so they don't need `Blob`/`URL.createObjectURL`. Returning
   * `null` leaves the element without a source, which simply means no
   * media session -- never an error. Ignored entirely on the MediaStream
   * route (`needsMediaStreamRoute()` true) -- that route's element gets
   * its content from `setStream()`, never a `src`. */
  anchorUrlFactory?: () => string | null;
  /** Default offset (seconds) for `seekbackward`/`seekforward` when the OS
   * doesn't supply `details.seekOffset` -- see the Media Session spec. */
  seekOffsetS?: number;
}

const DEFAULT_SEEK_OFFSET_S = 10;

/** Looped, so this is just the decode/pipeline granularity -- but it has
 * to clear Chrome's documented ~5s minimum for media-session eligibility
 * (Firefox accepted 3s when measured). 15s at 8 kHz mono is ~240 KiB. */
const ANCHOR_SECONDS = 15;
const ANCHOR_SAMPLE_RATE = 8000;
/** Below what headphones, laptop speakers and Bluetooth headsets
 * meaningfully reproduce -- the clip is inaudible in practice. */
const ANCHOR_FREQ_HZ = 20;
/** ~-34 dBFS: far above the browsers' silence thresholds (true digital
 * silence earns no media session), low enough to be harmless on the rare
 * system that does reproduce 20 Hz. */
const ANCHOR_AMPLITUDE = 0.02;

/** Builds the anchor clip -- a mono 16-bit WAV of a 20 Hz sine -- and
 * returns a blob URL for it, or `null` in an environment without
 * `Blob`/`URL.createObjectURL`. Generated rather than shipped so there's
 * no binary asset to add to the build, the service worker's precache or
 * the repo. See the module docstring for why each property matters. */
export function createAnchorObjectUrl(): string | null {
  if (typeof Blob === "undefined" || typeof URL === "undefined" || typeof URL.createObjectURL !== "function") {
    return null;
  }
  try {
    const frames = ANCHOR_SAMPLE_RATE * ANCHOR_SECONDS;
    const bytes = new ArrayBuffer(44 + frames * 2);
    const view = new DataView(bytes);
    const ascii = (offset: number, text: string) => {
      for (let i = 0; i < text.length; i++) view.setUint8(offset + i, text.charCodeAt(i));
    };
    ascii(0, "RIFF");
    view.setUint32(4, 36 + frames * 2, true);
    ascii(8, "WAVEfmt ");
    view.setUint32(16, 16, true); // PCM fmt chunk size
    view.setUint16(20, 1, true); // PCM
    view.setUint16(22, 1, true); // mono
    view.setUint32(24, ANCHOR_SAMPLE_RATE, true);
    view.setUint32(28, ANCHOR_SAMPLE_RATE * 2, true); // byte rate
    view.setUint16(32, 2, true); // block align
    view.setUint16(34, 16, true); // bits per sample
    ascii(36, "data");
    view.setUint32(40, frames * 2, true);
    for (let i = 0; i < frames; i++) {
      const sample = Math.sin((2 * Math.PI * ANCHOR_FREQ_HZ * i) / ANCHOR_SAMPLE_RATE) * ANCHOR_AMPLITUDE;
      view.setInt16(44 + i * 2, Math.round(sample * 32767), true);
    }
    return URL.createObjectURL(new Blob([bytes], { type: "audio/wav" }));
  } catch {
    // No anchor means no OS media session -- degraded, never broken.
    return null;
  }
}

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
  private nav: NavigatorForMediaRouting | undefined;
  private doc: Document | undefined;
  private audioEl: HTMLAudioElement | null = null;
  private attached = false;
  /** Blob URL backing the anchor element on the inaudible-anchor route,
   * kept so `detach()` can revoke it. Created once, on the first
   * `ensureAudioElement()`. Unused on the MediaStream route. */
  private anchorUrl: string | null = null;
  /** The stream last handed to `setStream()` -- lets it skip reassigning
   * `audioEl.srcObject` (which can cause an audible hiccup/reload) when
   * called repeatedly with the same stream, as `PlayerContext` does on
   * every `AudioEngine` state transition. Unused on the inaudible-anchor
   * route. */
  private currentStream: MediaStream | null = null;
  /** Decided once, from `opts.navigatorImpl`/the global `navigator`, at
   * construction time -- see `needsMediaStreamRoute()`'s docstring for the
   * two browsers this is actually choosing between and why getting it
   * wrong in either direction degrades rather than breaks playback. */
  private readonly useStreamRoute: boolean;

  constructor(
    private deps: MediaSessionDeps,
    private opts: MediaSessionControllerOptions = {},
  ) {
    this.nav =
      opts.navigatorImpl ?? (typeof navigator !== "undefined" ? (navigator as NavigatorForMediaRouting) : undefined);
    this.doc = opts.documentImpl ?? (typeof document !== "undefined" ? document : undefined);
    this.useStreamRoute = needsMediaStreamRoute(this.nav);
  }

  private get mediaSession(): MinimalMediaSession | undefined {
    return this.nav?.mediaSession;
  }

  /** Which of the two routes (see the module docstring) this controller
   * decided on for the running browser -- exposed so `PlayerContext` can
   * ask the SAME controller instance what it decided (rather than calling
   * `needsMediaStreamRoute()` a second time with a possibly different
   * `navigator` object) when it constructs `AudioEngine`'s
   * `routeThroughMediaStream` option, and so tests can assert on it
   * directly. */
  usesMediaStreamRoute(): boolean {
    return this.useStreamRoute;
  }

  /** Registers action handlers and mounts the hidden anchor `<audio>`
   * element. Idempotent -- a second call is a no-op. Safe to call in any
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

  /** Clears every action handler, tears down the anchor `<audio>`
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
   * playbackState` AND drives the anchor `<audio>` element's own
   * play/pause. The latter is not decoration: the OS reads playing-vs-
   * paused off the element, not off the property (see the module
   * docstring), so this is what keeps a headset's play/pause toggle
   * sending the right action. Call on every `AudioEngine` state
   * transition. */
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

  /** Sets (or, with `null`, clears) the anchor's real audio source --
   * MEANINGFUL ONLY on the MediaStream route (`usesMediaStreamRoute()`
   * true); a no-op otherwise, so calling it unconditionally on every
   * `AudioEngine` state transition (as `PlayerContext` does, right
   * alongside `setPlaybackState()`) is always safe regardless of which
   * route this controller decided on.
   *
   * `stream` is `AudioEngine.getMediaStream()` -- the engine's REAL output
   * once its `AudioContext` exists (`null` before that, e.g. before the
   * first `play()`, or after `destroy()`/a doc switch). Assigning it here
   * is what makes the anchor element play genuinely audible content
   * instead of the generated inaudible clip, which is what lets the
   * underlying `AudioContext` survive a screen lock on Chrome-on-Android
   * (see the module docstring's "TWO BROWSERS" section) -- whether it also
   * earns a media session there is secondary to that.
   *
   * No-ops if `stream` is already the currently-assigned one, avoiding an
   * unnecessary `srcObject` reassignment (a real reload/audible hiccup in
   * some engines) on a call that changes nothing. Safe in any
   * environment -- feature-detects `"srcObject" in` the element and
   * swallows any assignment error, same posture as every other browser
   * call in this class. */
  setStream(stream: MediaStream | null): void {
    if (!this.useStreamRoute) return;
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

  /** Creates and mounts the anchor `<audio>` element if it doesn't exist
   * yet. On the inaudible-anchor route, its generated clip is already
   * assigned and looping -- see the module docstring for what that clip is
   * and why. On the MediaStream route, no source is set here at all --
   * `setStream()` supplies `srcObject` once `AudioEngine`'s real output
   * exists; setting the generated clip's `src` too would be pointless
   * (`setStream()` overwrites it) and, worse, briefly audible-adjacent
   * before the first `setStream()` call if this element got played before
   * that happened. */
  private ensureAudioElement(): void {
    if (this.audioEl || !this.doc) return;
    try {
      const el = this.doc.createElement("audio");
      el.setAttribute("aria-hidden", "true");
      el.loop = true;
      el.preload = "auto";
      if (!this.useStreamRoute) {
        this.anchorUrl = (this.opts.anchorUrlFactory ?? createAnchorObjectUrl)();
        if (this.anchorUrl) el.src = this.anchorUrl;
      }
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
    const url = this.anchorUrl;
    this.audioEl = null;
    this.anchorUrl = null;
    this.currentStream = null;
    if (el) {
      try {
        el.pause();
      } catch {
        // ignore
      }
      try {
        // MediaStream route: release the real-audio reference. Harmless
        // no-op on the inaudible-anchor route (srcObject was never set).
        if ("srcObject" in el) (el as HTMLMediaElement & { srcObject: MediaStream | null }).srcObject = null;
      } catch {
        // ignore -- not critical to release eagerly
      }
      try {
        el.removeAttribute("src");
      } catch {
        // ignore -- not critical to release eagerly
      }
      try {
        el.remove();
      } catch {
        // ignore
      }
    }
    if (url && typeof URL !== "undefined" && typeof URL.revokeObjectURL === "function") {
      try {
        URL.revokeObjectURL(url);
      } catch {
        // ignore
      }
    }
  }

  private playAudioElement(): void {
    if (!this.audioEl) this.ensureAudioElement();
    const el = this.audioEl;
    if (!el) return;
    try {
      const p = el.play();
      // `play()` returns a Promise in real browsers; swallow rejection
      // (e.g. autoplay policy before the page's first user gesture, or
      // jsdom's "not implemented") -- this element drives OS integration
      // only, never load-bearing for the app's own state machine.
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
