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
 * Only the full-reset path bumps `generation` (it is the only path that
 * re-issues `onNeedChunk`); a free seek keeps in-flight deliveries valid.
 * A free seek while paused records the target in `pendingStart` so the
 * next `play()` starts there. `seekToChunk(id, off, { force: true })`
 * forces the full reset even for a buffered chunk (live voice switch).
 *
 * `gap_before_ms` -- rendered server-side as TRAILING silence
 * -----------------------------------------------------------
 * The `.webm` route (`audio_store.ensure_padded`, `chunk_pause`) bakes a
 * pause into the END of every segment: a fixed baseline plus the NEXT played
 * chunk's `gap_before_ms` (paragraph / heading gap). Trailing, so word timings
 * (offset 0 = segment start) stay valid. This class needs no gap logic: each
 * segment's `duration` is derived from what was appended (buffered end minus
 * prior end), so it already includes the pause, and `appendChunk()`'s
 * `gapBeforeMs` parameter is accepted but unused. (MSE can't express a true
 * timeline gap -- a hole between buffered ranges stalls playback -- which is
 * why the silence is part of the segment.)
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
  /** Set on a seek whose exact offset depends on the target's word timings,
   * which arrive with its audio (a voice switch continues at the same
   * sentence). Called once that audio is appended, before it makes a sound;
   * until then `offsetS` is an estimate. */
  resolveOffsetS?: () => number;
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

/** Gap jumper: a hole between two buffered ranges no wider than this is
 * treated as an encoder/codec-delay artifact (Chromium never plays across
 * one in MSE -- it sits in `waiting` forever) and is jumped. Anything
 * wider means a chunk is genuinely missing and must NOT be skipped. */
const GAP_JUMP_MAX_HOLE_S = 0.5;
/** Only jump once the playhead is this close to (or past) the end of its
 * buffered range, so a healthy playhead never loses audible audio. */
const GAP_JUMP_AT_END_S = 0.1;
/** Land this far inside the next range, past its first-sample rounding. */
const GAP_JUMP_EPSILON_S = 0.001;
const GAP_POLL_MS = 250;
/** Report a wait/stall in the console once it exceeds this. */
const STALL_LOG_AFTER_MS = 2000;
const DIAG_MIN_INTERVAL_MS = 1000;

function rangesToString(r: TimeRangesLike | undefined | null): string {
  if (!r) return "[]";
  const out: string[] = [];
  for (let i = 0; i < r.length; i++) out.push(`${r.start(i).toFixed(3)}-${r.end(i).toFixed(3)}`);
  return `[${out.join(", ")}]`;
}

/** Where to jump to when `t` is stuck at the end of a range / in a small
 * hole before the next one; null if no jump applies. Pure. */
export function planGapJump(
  buffered: TimeRangesLike,
  t: number,
  maxHoleS = GAP_JUMP_MAX_HOLE_S,
  atEndS = GAP_JUMP_AT_END_S,
): number | null {
  let prevEnd = -Infinity;
  let next = -1;
  for (let i = 0; i < buffered.length; i++) {
    if (buffered.start(i) <= t) prevEnd = Math.max(prevEnd, buffered.end(i));
    else {
      next = i;
      break;
    }
  }
  if (next === -1) return null;
  if (prevEnd > t + 1e-9 && prevEnd - t > atEndS) return null; // comfortably inside a range
  const holeStart = Math.max(t, prevEnd);
  const nextStart = buffered.start(next);
  if (nextStart - holeStart > maxHoleS) return null; // a real gap: missing chunk
  return nextStart + GAP_JUMP_EPSILON_S;
}

const DEFAULT_MIME = 'audio/webm; codecs="opus"';
/** How much buffered audio behind the playhead to retain before
 * `remove()`ing it. 60s is generous enough that a short backward nudge
 * (skip-back, re-hearing the last sentence) never has to hit the
 * full-reset seek path, while still bounding a 12-hour book's buffer to a
 * small, constant window rather than its whole history. */
const DEFAULT_BEHIND_WINDOW_S = 60;
/** A held-back start (see `startHoldS`) begins after this long regardless. */
export const MAX_START_HOLD_S = 15;
/** Tries per append (the first plus quota-eviction retries) before giving up and reporting. */
const MAX_APPEND_ATTEMPTS = 3;

type Task =
  | { kind: "append"; chunkId: string; data: BufferSource; attempts?: number }
  | { kind: "remove"; endS: number };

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
  /** How many seconds to wait before starting at `target`, whose audio is
   * appended with `bufferedS` (media seconds) ready to play from there, so
   * that playback doesn't run dry right after its first sentence (see
   * `startHold.ts`). Asked again after every append. Absent = never wait. */
  startHoldS?: (target: EnginePosition, bufferedS: number, lastChunkId: string) => number;
  /** Seconds of buffered history behind the playhead to retain before
   * eviction -- see `DEFAULT_BEHIND_WINDOW_S`. */
  behindWindowS?: number;
  /** Called when an append could not be completed (a non-recoverable
   * `appendBuffer` throw, or a `QuotaExceededError` that eviction could not
   * fix). The Prefetcher already marked that chunk delivered and will never
   * resend it, so the owner MUST re-deliver (e.g. a forced re-seek) -- the
   * engine never silently drops an append. */
  onAppendFailed?: (chunkId: string, err: unknown) => void;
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
  /** Running while a start is held back (`opts.startHoldS`). */
  private holdTimer: ReturnType<typeof setTimeout> | null = null;
  /** When the current hold began; bounds it to `MAX_START_HOLD_S`. */
  private holdSinceMs: number | null = null;
  private state: PlaybackState = "idle";
  private listener: ((s: PlaybackState) => void) | null = null;
  /** Bumped on every `seekToChunk()`/`destroy()` -- see the module
   * docstring's "Seek generations" section. */
  private generation = 0;
  private gapPollTimer: ReturnType<typeof setInterval> | null = null;
  private lastPollTime = -1;
  private waitTimer: ReturnType<typeof setTimeout> | null = null;
  private waitingSinceMs = 0;
  private lastDiagAtMs = -Infinity;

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
  get playbackRate(): number {
    return this.playbackRateValue;
  }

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
    element.addEventListener("stalled", this._onStalled);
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
   * stability) but UNUSED: the backend bakes the pause into the END of
   * `data` (see the module docstring's "gap_before_ms" section);
   * `ctxStart`/`duration` are derived from the whole appended segment,
   * pause included. If the engine is playing and waiting on exactly this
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
      // A synchronous throw leaves `updating` false with no `updateend`
      // coming. Never just drop an append: the Prefetcher already marked the
      // chunk delivered and will not resend it, so a silent drop is a skipped
      // chunk or a permanent stall.
      console.debug("MediaElementEngine: SourceBuffer operation threw", err);
      this.busy = false;
      if (task.kind === "append") {
        task.attempts = (task.attempts ?? 0) + 1;
        const isQuota = (err as { name?: string } | null)?.name === "QuotaExceededError";
        if (isQuota && task.attempts <= MAX_APPEND_ATTEMPTS && this.element) {
          // Buffer full: evict everything already played (behind the
          // playhead), then retry this SAME append once the remove lands.
          const plan = planEviction(this.entries, this.element.currentTime, 0);
          if (plan) {
            this.queue.unshift({ kind: "remove", endS: plan.removeEndS });
            this._pump();
            return;
          }
        }
        this.queue.shift();
        console.error(`MediaElementEngine: append of ${task.chunkId} failed`, err);
        this.opts.onAppendFailed?.(task.chunkId, err);
      } else {
        this.queue.shift(); // an invalid remove() range: nothing to re-deliver
      }
      this._pump();
    }
  }

  private _onSbUpdateEnd = (): void => {
    // `SourceBuffer.abort()` on an updating buffer (a forced re-seek / stall
    // recovery landing mid-append) makes the browser queue an `abort` and then
    // an `updateend` for the op it cancelled. That event arrives AFTER
    // `_resetBuffer` already started the next op (the `remove()`), so it must
    // not be mistaken for that op finishing: it would shift the wrong task off
    // the queue (e.g. record a queued append as done without ever appending
    // it -- a phantom zero-length entry, i.e. a skipped chunk or a permanent
    // stall). A real completion is always reported with `updating === false`
    // while a task is in flight.
    if (!this.busy || this.sourceBuffer?.updating) return;
    this.busy = false;
    const task = this.queue.shift();
    const sb = this.sourceBuffer;
    if (task?.kind === "append" && sb) {
      const newEndS = readBufferedEndS(sb.buffered);
      // The WHOLE appended segment, trailing pause included, is this
      // chunk's span (see the module docstring's "gap_before_ms" section).
      const durationS = Math.max(0, newEndS - this.priorEndS);
      const entry: TimelineEntry = {
        chunkId: task.chunkId,
        ctxStart: this.priorEndS,
        duration: durationS,
      };
      this.entries.push(entry);
      this._noteHoleAfterAppend(sb, task.chunkId);
      this._endStreamAfterLast();
      if (this.pendingStart?.chunkId === entry.chunkId) this._resolvePendingOffset();
      if (this.isPlaying && (this.holdTimer !== null || this.pendingStart?.chunkId === entry.chunkId)) {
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
      // What is gone now, not what was counted when it was planned: another
      // removal can have come in between.
      this.entries = this.entries.filter((e) => segmentEnd(e) > task.endS + 1e-6);
      // Removing audio opens an ended MediaSource again.
      this._endStreamAfterLast();
    }
    this._pump();
  };

  /** Tells the MediaSource that nothing follows, once the last chunk of the
   * document is in. Without it the element never reaches a native 'ended':
   * it waits for more at the end of the book, forever. */
  private _endStreamAfterLast(): void {
    const last = this.entries[this.entries.length - 1];
    if (!last || this.queue.some((t) => t.kind === "append")) return;
    if (this.opts.hasMoreAfter?.(last.chunkId) ?? false) return;
    if (this.mediaSource?.readyState !== "open") return;
    try {
      this.mediaSource.endOfStream();
    } catch {
      // Closed, or a SourceBuffer update raced this call.
    }
  }

  private _tryStartPending(): void {
    if (!this.pendingStart || !this.element) return;
    const target = this.pendingStart;
    const entry = this.entries.find((e) => e.chunkId === target.chunkId);
    if (!entry) {
      this._setState("buffering");
      this.opts.onNeedChunk?.(target.chunkId);
      return;
    }
    this._resolvePendingOffset();
    const holdMs = this._startHoldMs(entry);
    this._clearHoldTimer();
    if (holdMs > 0) {
      this.holdSinceMs ??= Date.now();
      this.holdTimer = setTimeout(() => {
        this.holdTimer = null;
        this._startAt(entry);
      }, holdMs);
      if (this.state !== "buffering") this._setState("buffering");
      return;
    }
    this._startAt(entry);
  }

  private _startAt(entry: TimelineEntry): void {
    const target = this.pendingStart;
    if (!target || !this.element || !this.isPlaying) return;
    this.holdSinceMs = null;
    this.pendingStart = null;
    this.element.currentTime = seekTargetTimeS(entry, target.offsetS);
    this._playElement();
    this._setState("playing");
  }

  /** Turns a pending target's estimated offset into the exact one, now that
   * its audio (and with it, its word timings) is here. */
  private _resolvePendingOffset(): void {
    const target = this.pendingStart;
    if (!target?.resolveOffsetS) return;
    this.pendingStart = { chunkId: target.chunkId, offsetS: target.resolveOffsetS() };
    this.lastKnown = { ...this.pendingStart };
  }

  /** Milliseconds to hold back a start at `entry` (the pending target's). */
  private _startHoldMs(entry: TimelineEntry): number {
    if (!this.opts.startHoldS || !this.pendingStart) return 0;
    const last = this.entries[this.entries.length - 1];
    const bufferedS = Math.max(0, segmentEnd(last) - seekTargetTimeS(entry, this.pendingStart.offsetS));
    const holdS = this.opts.startHoldS(this.pendingStart, bufferedS, last.chunkId);
    const heldS = this.holdSinceMs === null ? 0 : (Date.now() - this.holdSinceMs) / 1000;
    return Math.max(0, Math.min(holdS, MAX_START_HOLD_S - heldS) * 1000);
  }

  private _clearHoldTimer(): void {
    if (this.holdTimer !== null) clearTimeout(this.holdTimer);
    this.holdTimer = null;
  }

  private _cancelHold(): void {
    this._clearHoldTimer();
    this.holdSinceMs = null;
  }

  /** True while a start is deliberately held back to build up a buffer. */
  isHoldingStart(): boolean {
    return this.holdTimer !== null;
  }

  private _playElement(): void {
    if (!this.element) return;
    this._startGapPoll();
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
    this._cancelHold();
    this.element?.pause();
    this.isPlaying = false;
    this._stopGapPoll();
    this._clearWaitTimer();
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
    // Per the MSE spec `abort()` throws InvalidStateError unless the parent
    // MediaSource is "open". After `endOfStream()` it is "ended" (a seek after
    // the last chunk): nothing can be in flight then (`endOfStream()` itself
    // requires no updating SourceBuffer), so there is nothing to abort, and
    // the `timestampOffset` assignment below (like any append/remove) is what
    // re-opens an ended MediaSource. Skip abort() instead of relying on a
    // swallowed throw.
    if (this.mediaSource?.readyState !== "ended") {
      // Synchronously cancels whatever's in flight and clears `updating`
      // -- safe to call whether or not anything was actually in progress.
      try {
        sb.abort();
      } catch {
        // "closed" (torn down) -- nothing to abort.
      }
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
    // THIS one's `updateend` fires. `entries` is already cleared above;
    // this task exists purely to serialize with whatever gets queued next.
    // Getting this ordering wrong -- appending the re-requested chunk
    // before the old content actually finished clearing -- is exactly
    // "the classic MSE bug" this whole method exists to avoid.
    this.queue = endS > 0 ? [{ kind: "remove", endS }] : [];
    this.busy = false;
    this._pump();
  }

  /** `resetAndSeek` semantics: `seekToChunk(..., { force: true })` always
   * takes the full-reset path even if `chunkId` is still buffered -- used
   * for a live engine/voice switch, where the buffered audio is the OLD
   * voice and must be replaced.
   *
   * Seeks to `chunkId`/`offsetS`. Two paths, see the module docstring's
   * "Seeking: free vs. a full reset" section:
   *  - still buffered (not evicted): free -- just move `currentTime`.
   *  - evicted, or never appended: full reset + `onNeedChunk`, mirroring
   *    `AudioEngine.seekToChunk`'s always-discard-and-rebuild model. The
   *    element is paused until the new audio is placed at the target, so it
   *    plays neither the old buffer's tail nor the new chunk's start. */
  seekToChunk(
    chunkId: string,
    offsetS: number,
    opts?: { force?: boolean; resolveOffsetS?: () => number },
  ): void {
    this._cancelHold();
    if (!opts?.force && isBuffered(this.entries, chunkId)) {
      const entry = this.entries.find((e) => e.chunkId === chunkId);
      // Its audio is here, so what the offset waits for is too.
      offsetS = opts?.resolveOffsetS?.() ?? offsetS;
      if (entry && this.element) {
        this.element.currentTime = seekTargetTimeS(entry, offsetS);
      }
      // No generation bump here: nothing is re-requested, so fetches already
      // in flight are still valid for this (untouched) buffer.
      if (this.isPlaying) {
        this.pendingStart = null;
        this.lastKnown = { chunkId, offsetS };
        this._playElement();
        this._setState("playing");
      } else {
        // Paused: remember the target so a following `play()` starts here
        // instead of falling back to the oldest buffered entry.
        this.pendingStart = { chunkId, offsetS };
        this.lastKnown = { chunkId, offsetS };
        this._setState("paused");
      }
      return;
    }

    this.generation++;
    this.element?.pause();
    this._resetBuffer();
    this.pendingStart = { chunkId, offsetS };
    if (opts?.resolveOffsetS) this.pendingStart.resolveOffsetS = opts.resolveOffsetS;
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
    // Also while playing: the target's audio can already be appended while
    // the element hasn't been moved there (a held-back start).
    if (this.pendingStart) return { ...this.pendingStart };
    if (!this.element) return this.lastKnown;
    const t = this.element.currentTime;
    const idx = findEntryIndexAtTime(this.entries, t);
    if (idx !== -1) {
      const entry = this.entries[idx];
      const pos = { chunkId: entry.chunkId, offsetS: inChunkOffset(entry, t) };
      this.lastKnown = pos;
      return pos;
    }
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
    this._stopGapPoll();
    this._clearWaitTimer();
    this._setState("ended");
  };

  private _onWaiting = (): void => {
    // Native MSE underrun: the browser ran out of buffered data at the
    // playhead. Unlike `AudioEngine` (see its "Underruns" docstring
    // section), there is nothing to do here beyond reporting the state --
    // the element resumes automatically, from exactly `currentTime`, the
    // instant enough new data is appended (`_onPlaying` reports that).
    if (this.isPlaying) this._setState("buffering");
    this._onWaitBegin();
    this._maybeGapJump("waiting");
  };

  private _onStalled = (): void => {
    this._onWaitBegin();
    this._maybeGapJump("stalled");
  };

  private _onPlaying = (): void => {
    if (this.isPlaying) this._setState("playing");
    this._clearWaitTimer();
  };

  private _onTimeUpdate = (): void => {
    this._maybeEvict();
    if (this.waitTimer !== null && this.element && this.element.currentTime !== this.lastPollTime) {
      // Playhead moved: the wait (if any) is over.
      this._clearWaitTimer();
    }
    this.lastPollTime = this.element?.currentTime ?? -1;
  };

  // --- Gap jumper + diagnostics ------------------------------------------

  private _clearWaitTimer(): void {
    if (this.waitTimer !== null) clearTimeout(this.waitTimer);
    this.waitTimer = null;
  }

  private _onWaitBegin(): void {
    if (this.waitTimer !== null || !this.isPlaying) return;
    this.waitingSinceMs = Date.now();
    const tick = () => {
      this.waitTimer = null;
      if (!this.element || !this.isPlaying) return;
      this._diag(`waiting ${((Date.now() - this.waitingSinceMs) / 1000).toFixed(1)}s`);
      this.waitTimer = setTimeout(tick, STALL_LOG_AFTER_MS * 2);
    };
    this.waitTimer = setTimeout(tick, STALL_LOG_AFTER_MS);
  }

  private _startGapPoll(): void {
    if (this.gapPollTimer !== null) return;
    this.gapPollTimer = setInterval(this._gapPoll, GAP_POLL_MS);
  }

  private _stopGapPoll(): void {
    if (this.gapPollTimer !== null) clearInterval(this.gapPollTimer);
    this.gapPollTimer = null;
  }

  /** Poll while playing: if the playhead has not advanced since the last
   * tick (or the element reports < HAVE_FUTURE_DATA) it may be wedged at a
   * hole -- try the gap jumper. */
  private _gapPoll = (): void => {
    const el = this.element;
    if (!el || el.paused || !this.isPlaying) return;
    const t = el.currentTime;
    const stuck = t === this.lastPollTime || (typeof el.readyState === "number" && el.readyState < 3);
    this.lastPollTime = t;
    if (stuck) this._maybeGapJump("poll");
  };

  /** Jump over a tiny hole between buffered ranges (see
   * `GAP_JUMP_MAX_HOLE_S`). Returns whether it jumped. Never jumps while a
   * seek is pending or a remove() is in flight (ranges unstable), and never
   * over a hole wider than the tolerance (a missing chunk). The timeline is
   * unaffected: the next entry's ctxStart is the previous range's end, so
   * the landing point is inside the next chunk, a few ms past its start. */
  private _maybeGapJump(via: string): boolean {
    const el = this.element;
    if (!el || !this.isPlaying || this.pendingStart) return false;
    if ((el as { seeking?: boolean }).seeking) return false;
    if (this.busy && this.queue[0]?.kind === "remove") return false;
    const buffered = el.buffered as TimeRangesLike | undefined;
    if (!buffered || buffered.length < 2) return false;
    const t = el.currentTime;
    const target = planGapJump(buffered, t);
    if (target === null) return false;
    this._diag(`gap jump via ${via}: ${t.toFixed(3)} -> ${target.toFixed(3)}`, true);
    el.currentTime = target;
    this._clearWaitTimer();
    return true;
  }

  /** Real-browser evidence for the hole hypothesis: log whenever an append
   * left a hole in front of the new range. */
  private _noteHoleAfterAppend(sb: SourceBuffer, chunkId: string): void {
    const b = sb.buffered as TimeRangesLike;
    if (b.length < 2) return;
    const hole = b.start(b.length - 1) - b.end(b.length - 2);
    if (hole > 0.0005) this._diag(`hole of ${(hole * 1000).toFixed(1)}ms before ${chunkId}`);
  }

  /** One-line, rate-limited console diagnostic (`force` bypasses the limit
   * for events that are rare by construction, e.g. a jump). Public so the
   * stall watchdog's recovery can log the same state. */
  logDiagnostics(tag: string): void {
    this._diag(tag, true);
  }

  private _diag(tag: string, force = false): void {
    const now = Date.now();
    if (!force && now - this.lastDiagAtMs < DIAG_MIN_INTERVAL_MS) return;
    this.lastDiagAtMs = now;
    const el = this.element;
    const t = el?.currentTime ?? 0;
    const idx = findEntryIndexAtTime(this.entries, t);
    const near = this.entries
      .slice(Math.max(0, idx - 1), (idx === -1 ? this.entries.length : idx + 2) )
      .map((e) => `${e.chunkId}@${e.ctxStart.toFixed(3)}+${e.duration.toFixed(3)}`)
      .join(" ");
    console.warn(
      `[kotoba-player] ${tag} | t=${t.toFixed(3)} rate=${el?.playbackRate} readyState=${el?.readyState} ` +
        `networkState=${el?.networkState} buffered=${rangesToString(el?.buffered as TimeRangesLike | undefined)} ` +
        `chunk=${idx === -1 ? "none" : this.entries[idx].chunkId} queued=${this.queue.length} ` +
        `sbUpdating=${this.sourceBuffer?.updating} ms=${this.mediaSource?.readyState} state=${this.state} ` +
        `timeline=[${near}]`,
    );
  }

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
    this.queue.push({ kind: "remove", endS: plan.removeEndS });
    this._pump();
  }

  /** Full teardown -- stop everything, detach the element from its
   * `MediaSource`, and revoke the object URL (doc switch / unmount). Safe
   * to call even if `play()` was never invoked. */
  destroy(): void {
    this.generation++;
    this._cancelHold();
    this._stopGapPoll();
    this._clearWaitTimer();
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
      this.element.removeEventListener("stalled", this._onStalled);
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
