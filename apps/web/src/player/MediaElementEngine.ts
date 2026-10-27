/** MediaSource-backed playback engine -- M10.2. Same public surface as
 * `AudioEngine` (`setListener`/`getState`/`setGain`/`primeAt`/`play`/
 * `pause`/`seekToChunk`/`currentPosition`/`getChunkTiming`/`now`/
 * `destroy`), so `PlayerContext` can swap engines in M10.3 without any
 * consumer-facing change. NOT wired into `PlayerContext` yet -- this class
 * exists alongside `AudioEngine`, unused by the app, until that cutover.
 * Framework-free, like `AudioEngine`: never imports React, and the only
 * DOM/MSE surface it touches comes through the injected factories below
 * (tests provide fakes -- `MediaSource`/`SourceBuffer` don't exist in
 * jsdom at all).
 *
 * Why this replaces Web Audio scheduling
 * ----------------------------------------
 * `AudioEngine` decodes each chunk to an `AudioBuffer` and schedules a
 * fresh `AudioBufferSourceNode` for it by hand (`source.start(when,
 * offset)`), chaining nodes end to end. That's what makes client-side
 * `playbackRate` require a JS stretcher (soundtouchjs/WSOLA) -- which,
 * per the plan this implements, sounds "warbly and robotic" against a
 * real user A/B test. A real `<audio>` element's own `playbackRate` uses
 * the browser's native stretcher (same class of algorithm as `atempo`),
 * but only a media element gets that -- so playback has to actually go
 * through one, fed by a `MediaSource`/`SourceBuffer` instead of raw graph
 * nodes.
 *
 * ONE element, ONE `MediaSource`, ONE `SourceBuffer`, fed WebM/Opus
 * segments in document order via 'sequence' mode (see `_ensureReady()`):
 * each appended segment lands immediately after the previous one on the
 * timeline using browser-generated timestamps, NOT the timestamps baked
 * into each independently-remuxed `.webm` file (which all start at 0) --
 * so `appendChunk()` just hands over raw bytes in order with no manual
 * `timestampOffset` bookkeeping at all.
 *
 * No rate arithmetic anywhere in this file. `currentTime` already
 * advances in *media* time -- at 1.5x it simply advances faster -- so a
 * word at 4.2s in the source is at 4.2s in `currentTime` at every speed.
 * `AudioEngine`'s `1/rate` duration scaling has no equivalent to port; it
 * just doesn't exist here. (Speed itself IS this class's job as of
 * M10.3, but a thin one: `setPlaybackRate()` below just assigns
 * `element.playbackRate` -- the browser's own native, pitch-preserving
 * stretcher does the actual work, which is the whole point of this
 * engine existing. `preservesPitch` is left at the element's default
 * (`true` everywhere this app targets), so this class never touches it.)
 *
 * Every `AudioEngine.ts` docstring hazard, re-examined for MSE
 * --------------------------------------------------------------
 * - "Underruns" (`AudioEngine`'s `LEAD_S` clamp, `nextStart` chaining):
 *   STRUCTURALLY IMPOSSIBLE here. This class never calls anything like
 *   `source.start(when)` with a `when` that can fall behind the clock --
 *   it only ever sets `element.currentTime` (an explicit seek) or does
 *   nothing at all (letting the browser keep playing through whatever's
 *   buffered). When the `SourceBuffer` runs dry at the playhead, the
 *   browser stalls the element natively (`waiting`) and resumes
 *   automatically, from exactly `currentTime`, the instant more data is
 *   appended -- see `_onWaiting`. There is no "late chunk starts on top
 *   of the one still playing" failure mode to guard against, because
 *   nothing is ever scheduled ahead of when it will actually play.
 * - "Seek generations" (a late, abandoned async delivery talks over the
 *   current chunk): the AUDIBLE-OVERLAP failure mode is also structurally
 *   impossible -- there is exactly one element and one `SourceBuffer`;
 *   two things cannot play at once no matter what gets appended. But the
 *   underlying RACE is not engine-specific -- it's "an async fetch/decode
 *   can outlive the seek that requested it", which is just as real here
 *   (the caller fetches `.webm` bytes over the network asynchronously,
 *   same as `AudioEngine`'s caller decodes an `AudioBuffer`
 *   asynchronously). A stale delivery here would still corrupt the
 *   bookkeeping -- appending chunk B's bytes while `pendingStart` is
 *   actually waiting on chunk C would silently record the wrong
 *   `ctxStart` for B and leave C's request seemingly ignored. So
 *   `generation`/`getGeneration()` is KEPT, same shape as `AudioEngine`,
 *   guarding against corrupting the timeline rather than against overlap.
 * - Duplicate delivery for an already-appended (or already-queued) chunk:
 *   same guard as `AudioEngine.schedule()`, same reasoning (a second
 *   append would desync `entries` from the real `SourceBuffer` content
 *   and confuse the eviction/timeline math).
 *
 * What has NO equivalent, and why
 * ---------------------------------
 * - `getMediaStream()`/`routeThroughMediaStream` (M9's workaround for
 *   Chrome suspending the whole `AudioContext` when an Android screen
 *   locks, by routing real audio through a hidden anchor `<audio>`
 *   element so the OS treats the page as "really playing audio"):
 *   GONE. This class's `<audio>` element IS that real, playing media
 *   element already -- the whole reason M9 needed a workaround was that
 *   Web Audio playback alone never earns one. See the plan's "Context"
 *   section: this collapses into the same fix.
 * - `AudioEngine`'s `nextStart`/`ctxStart` chaining, `pendingStart`
 *   restart-from-scratch-on-every-seek, and the whole "chain forward"
 *   branch of `schedule()`: gone too. Appending a chunk that's simply
 *   next in the stream needs NO explicit action at all -- once
 *   `SourceBuffer` bytes exist, the browser keeps playing through them on
 *   its own. The only two places this class ever explicitly touches
 *   `currentTime`/`play()` are (a) starting playback from a pending
 *   target once its bytes exist (`_tryStartPending`) and (b) a seek whose
 *   target is still buffered (`seekToChunk`'s free path) -- see below.
 *
 * What's genuinely NEW here (no `AudioEngine` equivalent at all)
 * ------------------------------------------------------------------
 * Buffer eviction. A `SourceBuffer` cannot hold a 12-hour book (~5,600
 * chunks) -- Web Audio never had this problem (a decoded `AudioBuffer`
 * dropped from `store/audio.ts`'s LRU is just GC'd; nothing needed to
 * tell `AudioEngine` about it). This class owns a sliding window: it
 * evicts (`SourceBuffer.remove()`) buffered content well behind the
 * playhead as `timeupdate` fires (`_maybeEvict`, pure decision in
 * `mediaTimeline.planEviction`), and correspondingly drops the matching
 * prefix of its own `entries` bookkeeping so `getChunkTiming`/
 * `currentPosition` never claim a chunk is buffered when it isn't.
 * "Appending ahead" of the playhead has NO engine-side gate -- exactly
 * like `AudioEngine.schedule()`, this class trusts whoever calls
 * `appendChunk()` (a future Prefetcher-equivalent, M10.3+) to decide what
 * to fetch and when; this class's own job is only to actually get those
 * bytes into the `SourceBuffer` (serialized through `_pump()`, since
 * `appendBuffer()`/`remove()` are one-at-a-time-async) and to evict what
 * falls behind.
 *
 * Seeking: free vs. a full reset
 * ---------------------------------
 * Unlike `AudioEngine` (which restarts audio nodes on literally every
 * seek, even to an already-decoded chunk, because Web Audio has no
 * concept of "seek within what's already scheduled"), MSE supports real
 * random-access seeking within whatever's still buffered, for free: if
 * `chunkId` still has a live `entries` record (`mediaTimeline.isBuffered`
 * -- i.e. it hasn't been evicted), `seekToChunk` just sets
 * `element.currentTime` and, if playing, calls `element.play()`. No
 * network, no re-append, no state churn beyond that.
 *
 * The other path -- `chunkId` evicted, or never appended in the first
 * place (a big forward seek past the append cursor, or a seek before
 * ANY append happened yet) -- is "the classic MSE bug" the brief calls
 * out: 'sequence' mode can only append at the END of whatever's currently
 * buffered, so there is no way to splice a chunk back in at its old
 * position once evicted. The only safe fix is `_resetBuffer()`: abort any
 * in-flight append, `remove()` everything, reset the sequence's append
 * cursor back to 0 (`timestampOffset = 0` -- see that method's
 * docstring), and rebuild from scratch starting at the seek target, via
 * `onNeedChunk`. This mirrors `AudioEngine.seekToChunk`'s own model
 * (always discard and re-request) closely on purpose -- it's a
 * well-understood pattern already proven in this codebase, just applied
 * to the one case where MSE genuinely needs it instead of to every seek.
 *
 * `gap_before_ms` -- NOT currently rendered (correction, this unit's
 * -------------------------------------------------------------------
 * original assumption was wrong)
 * -----------------------------
 * The M10 plan called for baking `gap_before_ms` into the appended
 * segment as leading silence, and this file originally assumed M10.1 had
 * done exactly that. It hadn't: the landed M10.1 remux (`audio_store.py`,
 * `routers/audio.py`, commit `6e7b7bb`) is a pure `-c:a copy` container
 * change -- no silence, no gap, and the `.webm` route doesn't even
 * receive `gap_before_ms`. So there is currently NO pause before a
 * heading (or anywhere else `gap_before_ms` was nonzero) when playing
 * through this engine -- chunks butt together with zero gap, and
 * `mediaTimeline.ts` has no gap concept in its math at all as a result
 * (see that file's docstring).
 *
 * This is a real, deliberately deferred feature, not a dropped one.
 * `appendChunk()` still accepts `gapBeforeMs` (cost of carrying an
 * unused parameter is one number; dropping it now would just mean
 * threading it back through every call site again for M10.3) but
 * currently ignores it -- ctxStart/duration are computed from the WHOLE
 * appended segment's duration, nothing subtracted.
 *
 * MSE cannot express a true timeline gap the way Web Audio's silent
 * `nextStart` advance could: a real gap in a `SourceBuffer` (buffered
 * ranges with a hole between them) STALLS playback when the playhead
 * reaches it (native `waiting`, same as a genuine underrun) rather than
 * pausing politely for a fixed, predictable duration -- so restoring this
 * needs either (a) baking real silence into the segment server-side, the
 * original M10.1 plan, which keeps this class unchanged, or (b) this
 * class appending a small synthesized silence segment of its own
 * immediately before a chunk with `gapBeforeMs > 0`, in
 * `_onSbUpdateEnd`'s append-done branch. Either way, restoring it is
 * data feeding into ALREADY-correct plumbing (`appendChunk`'s signature,
 * the append queue), not a design change.
 */

import type { PlaybackState } from "../store/audio";
import {
  findEntryIndexAtTime,
  inChunkOffset,
  isBuffered,
  planEviction,
  seekTargetTimeS,
  segmentEnd,
  type TimelineEntry,
} from "./mediaTimeline";

export interface EngineChunkRef {
  id: string;
}

export interface ChunkTiming {
  ctxStart: number;
  duration: number;
}

export interface EnginePosition {
  chunkId: string;
  offsetS: number;
}

/** Structural subset of `TimeRanges` -- kept minimal (rather than
 * importing the DOM lib type) so fakes in tests don't need to implement
 * the full interface, same spirit as `AudioEngine.ScheduledBuffer`. */
export interface TimeRangesLike {
  length: number;
  start(index: number): number;
  end(index: number): number;
}

function readBufferedEndS(buffered: TimeRangesLike): number {
  return buffered.length > 0 ? buffered.end(buffered.length - 1) : 0;
}

const DEFAULT_MIME = 'audio/webm; codecs="opus"';
/** How much buffered audio behind the playhead to retain before
 * `remove()`ing it. 60s is generous enough that a short backward nudge
 * (skip-back, re-hearing the last sentence) never has to hit the
 * full-reset seek path, while still bounding a 12-hour book's buffer to a
 * small, constant window rather than its whole history. */
const DEFAULT_BEHIND_WINDOW_S = 60;

type Task =
  | { kind: "append"; chunkId: string; data: BufferSource }
  | { kind: "remove"; endS: number; dropCount: number };

export interface MediaElementEngineOptions {
  /** Factory for the (single, lazily-created) `<audio>` element -- tests
   * inject a fake, matching `AudioEngine`'s injected `ctxFactory`. */
  elementFactory: () => HTMLAudioElement;
  /** Factory for the `MediaSource` backing that element. Kept separate
   * from `elementFactory` purely for testability: `MediaSource` doesn't
   * exist in jsdom at all, so tests supply a fake that fires `sourceopen`
   * synchronously or on demand. */
  mediaSourceFactory: () => MediaSource;
  /** `URL.createObjectURL(mediaSource)`, injected because jsdom's
   * `URL.createObjectURL` doesn't accept (or need to understand) a
   * `MediaSource`. Defaults to the real global. */
  createObjectURL?: (source: MediaSource) => string;
  revokeObjectURL?: (url: string) => void;
  /** MIME type for `addSourceBuffer` -- WebM/Opus, per the M10.1 backend
   * route. */
  mimeType?: string;
  /** Whether more chunks exist after `chunkId` in the document -- decides
   * `buffering` vs `ended` when playback reaches the end of what's
   * appended so far, and whether `MediaSource.endOfStream()` is safe to
   * call after appending `chunkId`. Same contract as `AudioEngine`'s
   * option of the same name. */
  hasMoreAfter?: (chunkId: string) => boolean;
  /** Called when the engine needs a chunk that isn't buffered yet (a seek
   * target that's evicted or never appended, or a resume target the
   * caller never scheduled) -- same contract as `AudioEngine`'s option of
   * the same name. */
  onNeedChunk?: (chunkId: string) => void;
  /** Seconds of buffered history behind the playhead to retain before
   * eviction -- see `DEFAULT_BEHIND_WINDOW_S`. */
  behindWindowS?: number;
}

export class MediaElementEngine {
  private element: HTMLAudioElement | null = null;
  private mediaSource: MediaSource | null = null;
  private sourceBuffer: SourceBuffer | null = null;
  private objectUrl: string | null = null;

  private gainValue = 1;
  /** M10.3: playback speed, applied straight to `element.playbackRate` --
   * see `setPlaybackRate()`. Remembered (same pattern as `gainValue`) so an
   * element created later, lazily, starts at the right rate. */
  private playbackRateValue = 1;
  private entries: TimelineEntry[] = [];
  private queue: Task[] = [];
  private busy = false;
  /** `readBufferedEndS()` captured right before the in-flight append task
   * started, so its `updateend` can compute how much this ONE append grew
   * the buffer by (real MSE reports growth only as a `buffered` delta,
   * not per-append -- see `_onSbUpdateEnd`). */
  private priorEndS = 0;

  private isPlaying = false;
  private pendingStart: EnginePosition | null = null;
  private lastKnown: EnginePosition | null = null;
  private state: PlaybackState = "idle";
  private listener: ((s: PlaybackState) => void) | null = null;
  /** Bumped on every `seekToChunk()`/`destroy()` -- see the module
   * docstring's "Seek generations" section. */
  private generation = 0;

  constructor(private opts: MediaElementEngineOptions) {}

  setListener(fn: ((s: PlaybackState) => void) | null): void {
    this.listener = fn;
  }

  getState(): PlaybackState {
    return this.state;
  }

  private _setState(s: PlaybackState): void {
    this.state = s;
    this.listener?.(s);
  }

  /** Current seek generation -- see the module docstring's "Seek
   * generations" section. Callers that kick off an async fetch read this
   * at request time and tag the eventual `appendChunk()` call with it. */
  getGeneration(): number {
    return this.generation;
  }

  isElementCreated(): boolean {
    return this.element !== null;
  }

  /** Master volume, 0-1 -- applied to the element directly (no separate
   * gain node needed; `HTMLMediaElement.volume` IS the master gain here)
   * and remembered so an element created later starts at the same level. */
  setGain(v: number): void {
    this.gainValue = Math.min(1, Math.max(0, v));
    if (this.element) this.element.volume = this.gainValue;
  }

  /** Playback speed multiplier -- M10.3. Applied straight to
   * `element.playbackRate` (`preservesPitch` is left at the element's own
   * default, `true` everywhere this app targets, so this never touches
   * it): a real `<audio>` element's `playbackRate` runs through the
   * browser's native, pitch-preserving stretcher, which is the entire
   * reason this engine replaces `AudioEngine`'s hand-scheduled Web Audio
   * buffers -- see the module docstring. No word-timing or duration
   * arithmetic needed anywhere else: `currentTime` already advances in
   * media time regardless of rate. Falls back to `1` for a non-finite or
   * non-positive value, same tolerance as `AudioEngine`/`playbackMath.ts`
   * give a bad rate elsewhere in this app, rather than handing the
   * browser a value it would reject. */
  setPlaybackRate(rate: number): void {
    this.playbackRateValue = rate > 0 && Number.isFinite(rate) ? rate : 1;
    if (this.element) this.element.playbackRate = this.playbackRateValue;
  }

  /** Prime the engine to start at `chunkId`/`offsetS` without playing --
   * used to restore a saved reading position on open. Pure bookkeeping,
   * same as `AudioEngine.primeAt`: it doesn't touch the element or ask
   * for the chunk itself, the caller arranges delivery separately. */
  primeAt(chunkId: string, offsetS: number): void {
    this.pendingStart = { chunkId, offsetS };
    this.lastKnown = { chunkId, offsetS };
  }

  /** Lazily creates the `<audio>` element + `MediaSource` + `SourceBuffer`
   * chain (on first `appendChunk()` or `play()`, whichever comes first)
   * and wires it up. Idempotent. */
  private _ensureReady(): void {
    if (this.element) return;
    const element = this.opts.elementFactory();
    const mediaSource = this.opts.mediaSourceFactory();
    this.element = element;
    this.mediaSource = mediaSource;

    const createObjectURL = this.opts.createObjectURL ?? ((ms: MediaSource) => URL.createObjectURL(ms));
    this.objectUrl = createObjectURL(mediaSource);
    element.src = this.objectUrl;
    element.volume = this.gainValue;
    // Whatever `setPlaybackRate()` was last called with (or the default 1,
    // if never) -- see that method's docstring.
    element.playbackRate = this.playbackRateValue;

    element.addEventListener("ended", this._onEnded);
    element.addEventListener("waiting", this._onWaiting);
    element.addEventListener("playing", this._onPlaying);
    element.addEventListener("timeupdate", this._onTimeUpdate);
    element.addEventListener("error", this._onError);

    const onSourceOpen = () => {
      if (!this.mediaSource || this.sourceBuffer) return; // already created / torn down since
      const sb = this.mediaSource.addSourceBuffer(this.opts.mimeType ?? DEFAULT_MIME);
      // 'sequence' mode: each appended segment lands immediately after the
      // previously appended one, using browser-generated timestamps --
      // NOT the timestamps baked into each independently-remuxed `.webm`
      // file (which all start at 0). This is the whole reason
      // `appendChunk()` needs no manual `timestampOffset` math. See the
      // module docstring.
      sb.mode = "sequence";
      sb.addEventListener("updateend", this._onSbUpdateEnd);
      this.sourceBuffer = sb;
      this._pump();
    };
    if (mediaSource.readyState === "open") {
      onSourceOpen();
    } else {
      mediaSource.addEventListener("sourceopen", onSourceOpen, { once: true });
    }
  }

  /** Append a chunk's already-fetched WebM/Opus segment bytes, in
   * document order. The gap-before parameter is accepted (kept for API
   * stability -- M10.3's caller already has `chunk.gap_before_ms` in
   * hand) but currently UNUSED: the M10.1 backend doesn't bake gap
   * silence into `data` (see the module docstring's "gap_before_ms"
   * section for the full story and the restoration plan); `ctxStart`/
   * `duration` are derived from the whole appended segment, nothing
   * subtracted. If the engine is playing and waiting on exactly this
   * chunk (the pending start/resume/seek target), playback starts from
   * it once the append completes. Otherwise it just becomes available
   * for later -- no other action needed, see the module docstring. */
  appendChunk(chunk: EngineChunkRef, data: BufferSource, _gapBeforeMs: number, generation?: number): void {
    if (
      this.entries.some((e) => e.chunkId === chunk.id) ||
      this.queue.some((t) => t.kind === "append" && t.chunkId === chunk.id)
    ) {
      // Duplicate delivery for a chunk already appended or already queued
      // -- see `AudioEngine.schedule()`'s identical guard for why this
      // matters even with the dedicated stale-generation guard below (a
      // second append would desync `entries` from the real `SourceBuffer`
      // content and confuse eviction/timeline math).
      console.debug(`MediaElementEngine.appendChunk: ignoring duplicate append for chunk ${chunk.id}`);
      return;
    }
    const matchesPending = this.pendingStart?.chunkId === chunk.id;
    if (generation !== undefined && generation !== this.generation && !matchesPending) {
      console.debug(
        `MediaElementEngine.appendChunk: dropping stale delivery for chunk ${chunk.id} ` +
          `(generation ${generation}, current ${this.generation})`,
      );
      return;
    }
    this._ensureReady();
    this.queue.push({ kind: "append", chunkId: chunk.id, data });
    this._pump();
  }

  /** Serializes `SourceBuffer.appendBuffer()`/`remove()` calls -- both are
   * async (only one may be in flight at a time; the spec throws
   * `InvalidStateError` on a second call while `updating` is true), so
   * every mutation goes through this one-at-a-time queue instead of
   * calling the `SourceBuffer` directly. */
  private _pump(): void {
    if (this.busy) return;
    const sb = this.sourceBuffer;
    if (!sb) return; // not created yet (still waiting on 'sourceopen') -- _ensureReady's onSourceOpen re-pumps
    const task = this.queue[0];
    if (!task) return;
    if (sb.updating) return; // a remove()/append() from elsewhere is still in flight; _onSbUpdateEnd re-pumps

    this.busy = true;
    try {
      if (task.kind === "append") {
        this.priorEndS = readBufferedEndS(sb.buffered);
        sb.appendBuffer(task.data);
      } else {
        sb.remove(0, task.endS);
      }
    } catch (err) {
      // A synchronous throw here (e.g. `QuotaExceededError` on append, or
      // an invalid `remove()` range) leaves `updating` false with no
      // `updateend` coming -- drop the offending task rather than spin on
      // it forever. Production hardening for `QuotaExceededError`
      // specifically (evict harder, then retry the SAME append) is real
      // browser behavior this unit can't exercise in jsdom; see this
      // class's test file and the M10.2 report for what's unverified.
      console.debug("MediaElementEngine: SourceBuffer operation threw", err);
      this.busy = false;
      this.queue.shift();
      this._pump();
    }
  }

  private _onSbUpdateEnd = (): void => {
    this.busy = false;
    const task = this.queue.shift();
    const sb = this.sourceBuffer;
    if (task?.kind === "append" && sb) {
      const newEndS = readBufferedEndS(sb.buffered);
      // The WHOLE appended segment is this chunk's audio -- no gap to
      // subtract (see the module docstring's "gap_before_ms" section).
      const durationS = Math.max(0, newEndS - this.priorEndS);
      const entry: TimelineEntry = {
        chunkId: task.chunkId,
        ctxStart: this.priorEndS,
        duration: durationS,
      };
      this.entries.push(entry);
      if (!(this.opts.hasMoreAfter?.(entry.chunkId) ?? false)) {
        // Last chunk of the document just landed -- tell the MediaSource
        // so the element can actually reach a native 'ended' state once
        // playback catches up to it. Without this, `endOfStream()` is
        // never called and the tail behaves like an underrun forever
        // (native `waiting`, never `ended`).
        try {
          this.mediaSource?.endOfStream();
        } catch {
          // Already ended/closed, or a SourceBuffer update raced this
          // call -- harmless; the state just won't flip to "true end of
          // stream" a moment sooner or later than it otherwise would.
        }
      }
      if (this.isPlaying && this.pendingStart?.chunkId === entry.chunkId) {
        this._tryStartPending();
      } else if (this.isPlaying && !this.pendingStart && this.entries.length === 1) {
        // Cold start: `play()` was called before anything was ever
        // appended (no `primeAt`/`seekToChunk` set a target -- e.g. a
        // brand-new document), so this IS the first chunk arriving.
        // Mirrors `AudioEngine.schedule()`'s "chaining forward" fallback
        // for this exact case; every later append (`entries.length` > 1)
        // needs no such fallback, see "Chaining forward" below.
        this.pendingStart = { chunkId: entry.chunkId, offsetS: 0 };
        this._tryStartPending();
      }
      // Chaining forward needs NO other action: once bytes exist in the
      // `SourceBuffer`, the browser keeps playing through them on its own
      // (see the module docstring's "What's genuinely NEW" section for
      // the contrast with `AudioEngine`).
    } else if (task?.kind === "remove") {
      this.entries.splice(0, task.dropCount);
    }
    this._pump();
  };

  private _tryStartPending(): void {
    if (!this.pendingStart || !this.element) return;
    const target = this.pendingStart;
    const entry = this.entries.find((e) => e.chunkId === target.chunkId);
    if (!entry) {
      this._setState("buffering");
      this.opts.onNeedChunk?.(target.chunkId);
      return;
    }
    this.pendingStart = null;
    this.element.currentTime = seekTargetTimeS(entry, target.offsetS);
    this._playElement();
    this._setState("playing");
  }

  private _playElement(): void {
    if (!this.element) return;
    const p = this.element.play();
    if (p && typeof p.then === "function") {
      // Autoplay/user-gesture rejection -- surfaced to the user via the
      // browser's own UI already; nothing productive to do here beyond
      // not throwing an unhandled rejection. `AudioEngine` has no
      // gesture requirement of its own to fail this way, but is equally
      // silent about its `ctx.resume()` rejections.
      p.catch(() => {});
    }
  }

  /** (Re)starts playback from `pendingStart`, or from the first appended
   * entry if nothing is pending yet. Same shape as `AudioEngine.play()`,
   * including the redundant-call guard. */
  play(): void {
    if (this.isPlaying && !this.pendingStart) {
      return;
    }
    this._ensureReady();
    if (this.state === "ended") return; // caller should seek to restart

    this.isPlaying = true;

    if (!this.pendingStart) {
      if (this.entries.length === 0) {
        this._setState("loading");
        return;
      }
      this.pendingStart = { chunkId: this.entries[0].chunkId, offsetS: 0 };
    }
    this._tryStartPending();
  }

  /** Pauses the element and remembers the exact chunk/offset to resume
   * from. Unlike `AudioEngine.pause()`, nothing needs to be torn down and
   * rebuilt: the `SourceBuffer`'s content is untouched by pausing, so
   * `play()` resuming the SAME chunk is just `element.play()` again --
   * `currentTime` is already sitting exactly where playback stopped. */
  pause(): void {
    if (!this.isPlaying) {
      if (this.state !== "ended") this._setState("paused");
      return;
    }
    const pos = this.currentPosition();
    this.element?.pause();
    this.isPlaying = false;
    if (pos) {
      this.pendingStart = pos;
      this.lastKnown = pos;
    }
    this._setState("paused");
  }

  /** Resets the `SourceBuffer` back to empty and re-anchors 'sequence'
   * mode's append cursor at 0, so the next `appendChunk()` starts a fresh
   * sequence from the beginning of the timeline rather than wherever the
   * old one left off. Used only by `seekToChunk`'s evicted/not-yet-
   * appended path -- see that method's docstring for why a free
   * `currentTime` seek isn't available there. */
  private _resetBuffer(): void {
    this.entries = [];
    const sb = this.sourceBuffer;
    if (this.element) this.element.currentTime = 0;
    if (!sb) {
      this.queue = [];
      this.busy = false;
      return;
    }
    try {
      // Synchronously cancels whatever's in flight and clears `updating`
      // -- safe to call whether or not anything was actually in progress.
      sb.abort();
    } catch {
      // Not updating -- nothing to abort. Fine.
    }
    // 'sequence' mode tracks a "group start timestamp" that a plain
    // `remove()` does NOT reset -- per spec, explicitly setting
    // `timestampOffset` IS what re-anchors it, so the next append starts
    // a fresh sequence at t=0 instead of resuming whatever timestamp the
    // old (about-to-be-removed) content left off at. `abort()` just
    // synchronously cleared `updating`, so this is safe to do right now
    // (setting it while `updating` is true throws). This exact recipe
    // (abort + remove + timestampOffset=0) is the documented MSE pattern
    // for "start a sequence over"; its cross-browser behavior can't be
    // exercised in jsdom -- see the M10.2 report.
    try {
      sb.timestampOffset = 0;
    } catch {
      // Best effort -- the next append's `updateend` still computes
      // `entry.ctxStart` from `priorEndS` (0, once `buffered` is empty),
      // so this class's OWN bookkeeping stays correct either way; only a
      // real browser's actual placement of the next segment could be off.
    }
    const endS = readBufferedEndS(sb.buffered);
    // Route the actual `remove()` through the SAME serialized task queue
    // every other mutation goes through, rather than calling it directly
    // and hoping nothing races it -- `_pump()` only starts the NEXT task
    // (e.g. the re-append `onNeedChunk`'s caller triggers below) once
    // THIS one's `updateend` fires. `dropCount: 0` because `entries` is
    // already cleared above; this task exists purely to serialize with
    // whatever gets queued next, not to drop any more bookkeeping.
    // Getting this ordering wrong -- appending the re-requested chunk
    // before the old content actually finished clearing -- is exactly
    // "the classic MSE bug" this whole method exists to avoid.
    this.queue = endS > 0 ? [{ kind: "remove", endS, dropCount: 0 }] : [];
    this.busy = false;
    this._pump();
  }

  /** Seeks to `chunkId`/`offsetS`. Two paths, see the module docstring's
   * "Seeking: free vs. a full reset" section:
   *  - still buffered (not evicted): free -- just move `currentTime`.
   *  - evicted, or never appended: full reset + `onNeedChunk`, mirroring
   *    `AudioEngine.seekToChunk`'s always-discard-and-rebuild model. */
  seekToChunk(chunkId: string, offsetS: number): void {
    this.generation++;
    if (isBuffered(this.entries, chunkId)) {
      const entry = this.entries.find((e) => e.chunkId === chunkId);
      if (entry && this.element) {
        this.element.currentTime = seekTargetTimeS(entry, offsetS);
      }
      this.pendingStart = null;
      this.lastKnown = { chunkId, offsetS };
      if (this.isPlaying) {
        this._playElement();
        this._setState("playing");
      } else {
        this._setState("paused");
      }
      return;
    }

    this._resetBuffer();
    this.pendingStart = { chunkId, offsetS };
    this.lastKnown = { chunkId, offsetS };
    if (this.isPlaying) {
      this._setState("seeking");
    } else {
      this._setState("paused");
    }
    this.opts.onNeedChunk?.(chunkId);
  }

  /** Current chunk + intra-chunk offset, derived from `element.currentTime`.
   * Falls back to the last known position while idle/paused/buffering
   * (nothing currently buffered at `currentTime`, or the element doesn't
   * exist yet). */
  currentPosition(): EnginePosition | null {
    if (this.pendingStart && !this.isPlaying) return { ...this.pendingStart };
    if (!this.element) return this.pendingStart ? { ...this.pendingStart } : this.lastKnown;
    const t = this.element.currentTime;
    const idx = findEntryIndexAtTime(this.entries, t);
    if (idx !== -1) {
      const entry = this.entries[idx];
      const pos = { chunkId: entry.chunkId, offsetS: inChunkOffset(entry, t) };
      this.lastKnown = pos;
      return pos;
    }
    if (this.pendingStart) return { ...this.pendingStart };
    return this.lastKnown;
  }

  /** For the Highlighter: the recorded `{ctxStart, duration}` for a
   * chunk, if it's currently buffered (appended and not yet evicted). */
  getChunkTiming(chunkId: string): ChunkTiming | undefined {
    const e = this.entries.find((x) => x.chunkId === chunkId);
    return e ? { ctxStart: e.ctxStart, duration: e.duration } : undefined;
  }

  /** Ids of every chunk currently appended to the SourceBuffer (and not yet
   * evicted) -- i.e. audio the `<audio>` element can play right now without
   * any further fetch. Feeds the player bar's "in memory" buffer layer. */
  getBufferedChunkIds(): string[] {
    return this.entries.map((e) => e.chunkId);
  }

  /** `element.currentTime`, or 0 before the element exists. */
  now(): number {
    return this.element?.currentTime ?? 0;
  }

  private _onEnded = (): void => {
    if (!this.isPlaying) return;
    this.isPlaying = false;
    this._setState("ended");
  };

  private _onWaiting = (): void => {
    // Native MSE underrun: the browser ran out of buffered data at the
    // playhead. Unlike `AudioEngine` (see its "Underruns" docstring
    // section), there is nothing to do here beyond reporting the state --
    // the element resumes automatically, from exactly `currentTime`, the
    // instant enough new data is appended (`_onPlaying` reports that).
    if (this.isPlaying) this._setState("buffering");
  };

  private _onPlaying = (): void => {
    if (this.isPlaying) this._setState("playing");
  };

  private _onTimeUpdate = (): void => {
    this._maybeEvict();
  };

  private _onError = (): void => {
    console.debug("MediaElementEngine: media element error", this.element?.error);
  };

  /** Evicts buffered history well behind the playhead -- see
   * `mediaTimeline.planEviction` for the pure decision. Driven by
   * `timeupdate` (fires periodically during playback), same trigger a
   * real browser already gives for free; no engine-owned poll loop
   * needed. */
  private _maybeEvict(): void {
    if (!this.sourceBuffer || !this.element) return;
    if (this.queue.some((t) => t.kind === "remove")) return; // one pending eviction at a time is enough
    const plan = planEviction(this.entries, this.element.currentTime, this.opts.behindWindowS ?? DEFAULT_BEHIND_WINDOW_S);
    if (!plan) return;
    this.queue.push({ kind: "remove", endS: plan.removeEndS, dropCount: plan.dropCount });
    this._pump();
  }

  /** Full teardown -- stop everything, detach the element from its
   * `MediaSource`, and revoke the object URL (doc switch / unmount). Safe
   * to call even if `play()` was never invoked. */
  destroy(): void {
    this.generation++;
    this.queue = [];
    this.entries = [];
    this.isPlaying = false;
    this.pendingStart = null;

    if (this.sourceBuffer) {
      this.sourceBuffer.removeEventListener("updateend", this._onSbUpdateEnd);
    }
    if (this.element) {
      this.element.removeEventListener("ended", this._onEnded);
      this.element.removeEventListener("waiting", this._onWaiting);
      this.element.removeEventListener("playing", this._onPlaying);
      this.element.removeEventListener("timeupdate", this._onTimeUpdate);
      this.element.removeEventListener("error", this._onError);
      try {
        this.element.pause();
      } catch {
        // ignore
      }
      this.element.src = "";
    }
    if (this.objectUrl) {
      const revoke = this.opts.revokeObjectURL ?? ((u: string) => URL.revokeObjectURL(u));
      try {
        revoke(this.objectUrl);
      } catch {
        // ignore
      }
    }
    this.element = null;
    this.mediaSource = null;
    this.sourceBuffer = null;
    this.objectUrl = null;
    this.busy = false;
    this._setState("idle");
  }
}

// `segmentEnd` is re-exported so tests (and any future caller) can build
// realistic fake `TimeRanges` from expected entries without duplicating
// this arithmetic.
export { segmentEnd };
