/** Web Audio scheduling state machine. Framework-free — never imports React
 * or touches the DOM beyond the injected `AudioContext`. See the plan's
 * "Player / highlighting" section for the spec this implements.
 *
 * Scheduling model
 * -----------------
 * Chunks are appended via `schedule()` as they're decoded (by the
 * Prefetcher, in document order). While playing, each newly scheduled
 * chunk is chained onto a running `nextStart` cursor: its own
 * `gapBeforeMs` is added as silence *before* it starts (so a chunk's gap
 * represents the pause that precedes it, e.g. "1s before headings"), then
 * `nextStart` advances by the chunk's duration so the *next* chunk's own
 * gap/duration compounds correctly. This is a small refinement of the
 * plan's literal pseudocode (`nextStart += duration + gap`, gap applied
 * trailing) — applying a chunk's gap before itself is what actually
 * produces "pause before headings"; the two are equivalent in total
 * schedule length, just shifted by one chunk, and this way each chunk's
 * own `gap_before_ms` does what its name says.
 *
 * A single `chunkId -> {ctxStart, duration}` map records, for every
 * chunk with an active (or previously active) scheduled source, the
 * context time at which the chunk's own audio-buffer offset 0 sounds.
 * `ctxStart` is computed as `startAt - innerOffset` so the formula
 * `t - ctxStart` gives the correct in-chunk offset even when a chunk was
 * started mid-buffer (resume from pause, or a seek).
 *
 * Pause / resume / seek all funnel through one `pendingStart` field: "the
 * chunk + intra-chunk offset we should (re)start playback from". `pause()`
 * captures the current position into it and stops all sources but keeps
 * `entries` (so resuming replays already-decoded chunks with no network
 * round-trip). `seekToChunk()` also sets it, but additionally clears
 * `entries` and asks the caller (via `onNeedChunk`) to fetch/decode that
 * chunk — playback actually restarts once `schedule()` delivers it.
 *
 * Underruns
 * ----------
 * `nextStart` is a pure schedule-time cursor, and it can fall behind
 * `ctx.currentTime` whenever the schedule runs dry: the tail chunk ends,
 * `_handleEnded` goes to `buffering`, and the next chunk only arrives
 * from the Prefetcher some seconds later (slow synthesis, a cold cache, a
 * flaky network). Web Audio starts a source whose `when` is already in
 * the past immediately and plays it whole, so that late chunk sounds
 * `stall` seconds later than the schedule thinks it does -- and every
 * chunk chained after it would be started `stall` seconds before the
 * previous one actually finishes, i.e. permanently talking over itself
 * at every boundary until the next seek. `_startEntry` therefore clamps
 * every start to `ctx.currentTime + LEAD_S`, which re-anchors the cursor
 * to the real clock as soon as playback catches up with it.
 *
 * Seek generations
 * -----------------
 * A chunk requested via `onNeedChunk` (a seek/resume target, or an
 * ahead-of-playhead prefetch) is decoded *asynchronously* by the caller
 * (`Prefetcher`) and delivered back via `schedule()` some unknown time
 * later. If the user seeks again before that delivery arrives, the first
 * request is now stale: without tracking that, its late `schedule()` call
 * would (a) sit inertly in `entries` blocking a future legitimate
 * redelivery of the same chunk id (see `schedule()`'s duplicate guard), or
 * worse, (b) reach `schedule()` while a *different* chunk is already
 * actively playing with nothing else pending, hitting the plain
 * "chain forward" branch and getting appended — and started — right after
 * whatever's actually playing. That's the "switching sections gets stuck,
 * then talks over itself" bug: a late, abandoned chunk plays alongside (or
 * right after, sometimes with a `nextStart` already behind
 * `ctx.currentTime`, i.e. audibly overlapping) the chunk the user actually
 * seeked to.
 *
 * `generation` is a counter bumped on every `seekToChunk()` (and
 * `destroy()`). Callers that initiate an async decode tag the eventual
 * `schedule()` call with the generation that was live *when the decode was
 * requested* (see `Prefetcher`'s `getGeneration` dep / `DecodedPayload
 * .generation`, threaded through by `PlayerContext`). `schedule()` drops
 * any delivery whose generation is stale UNLESS it's exactly the chunk
 * `pendingStart` is currently waiting for — `pendingStart` is always
 * overwritten in full by the latest `seekToChunk()`, so matching it is
 * proof of current relevance regardless of which generation's fetch
 * produced the bytes (this specifically keeps a double-seek onto the same
 * still-loading chunk from stalling forever). Anything else stale --
 * chunks belonging to an abandoned seek target that isn't what's currently
 * wanted -- is dropped before it ever reaches `entries`.
 */

import type { PlaybackState } from "../store/audio";

export interface ScheduledBuffer {
  /** Buffer duration in seconds — kept separate from `buffer.duration` so
   * tests can use fake buffers that don't implement the full interface. */
  duration: number;
}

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

interface Entry {
  chunkId: string;
  buffer: AudioBuffer;
  gapBeforeMs: number;
  source?: AudioBufferSourceNode;
}

export interface AudioEngineOptions {
  /** Factory for the (single, lazily-created) playback `AudioContext`.
   * Tests pass a fake so scheduling can be driven with a manual clock. */
  ctxFactory: () => AudioContext;
  /** Whether more chunks exist after `chunkId` in the document — decides
   * `buffering` vs `ended` when the schedule runs dry. Defaults to a
   * function returning `false` (so an engine with no doc knowledge just
   * ends), the real app wires this to the chunk list. */
  hasMoreAfter?: (chunkId: string) => boolean;
  /** Called when the engine needs a chunk that isn't in its `entries` yet
   * (a seek target, or a resume target the caller never scheduled) — the
   * caller (Prefetcher/controller) should prioritize decoding it and then
   * call `schedule()` once it's ready. */
  onNeedChunk?: (chunkId: string) => void;
  /** M9: route the master gain into a `MediaStreamAudioDestinationNode`
   * instead of straight to `ctx.destination`, so `player/mediaSession.ts`
   * can play this engine's REAL output through its anchor `<audio>`
   * element (via `getMediaStream()` + that module's `setStream()`) rather
   * than a generated inaudible clip.
   *
   * This class has no platform opinion of its own — same as everywhere
   * else it stays framework/DOM-free beyond the injected `AudioContext` —
   * it just does whatever it's told. The decision of WHICH way to route
   * belongs to `player/mediaSession.ts`'s `needsMediaStreamRoute()`, which
   * `PlayerContext` reads once and passes in here as this flag. See that
   * function's docstring, and `_ensureCtx()` below, for why this is a real
   * per-browser decision and not a constant: Firefox earns no media
   * session at all for a MediaStream-backed element (measured — this is
   * why `dd4cd57` moved this class OFF the MediaStream route in the first
   * place), while Chrome on Android suspends the whole `AudioContext` the
   * instant the screen locks unless real audio is flowing through a media
   * element — the exact route that buys nothing on Firefox is what Chrome
   * needs to keep playing at all. Both are real, both are measured/
   * reported against a real device, and neither is going away — this flag
   * is the seam that lets both stay true. Defaults to `false` (the plain,
   * maximally-compatible path) so every existing caller that doesn't pass
   * it keeps today's behavior byte-for-byte. */
  routeThroughMediaStream?: boolean;
}

const LEAD_S = 0.05;
const EPS = 1e-6;

export class AudioEngine {
  private ctx: AudioContext | null = null;
  private gainNode: GainNode | null = null;
  /** Only created when `opts.routeThroughMediaStream` is true AND the
   * runtime supports `createMediaStreamDestination` — see `_ensureCtx()`.
   * `null` otherwise, including on the plain `ctx.destination` route. */
  private mediaStreamDest: MediaStreamAudioDestinationNode | null = null;
  private gainValue = 1;
  private entries: Entry[] = [];
  private timeline = new Map<string, ChunkTiming>();
  private nextStart = 0;
  private isPlaying = false;
  private pendingStart: EnginePosition | null = null;
  private lastKnown: EnginePosition | null = null;
  private state: PlaybackState = "idle";
  private listener: ((s: PlaybackState) => void) | null = null;
  /** Bumped on every `seekToChunk()`/`destroy()` — see the module
   * docstring's "Seek generations" section. */
  private generation = 0;

  constructor(private opts: AudioEngineOptions) {}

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

  private _ensureCtx(): AudioContext {
    if (!this.ctx) {
      this.ctx = this.opts.ctxFactory();
      // Master gain sits between every source and the destination so
      // `setGain()` (and a freshly-restored volume on doc/context
      // recreation) applies uniformly regardless of how many sources have
      // been created so far.
      this.gainNode = this.ctx.createGain();
      this.gainNode.gain.value = this.gainValue;
      // EXACTLY ONE of these two branches runs — never both, or the two
      // outputs would double-play (an audible echo) whenever the
      // MediaStream one is ALSO genuinely audible. See
      // `AudioEngineOptions.routeThroughMediaStream`'s docstring for the
      // full cross-browser reasoning; this is just the two branches it
      // decides between:
      if (this.opts.routeThroughMediaStream && typeof this.ctx.createMediaStreamDestination === "function") {
        // M9 / Chrome-on-Android route: `player/mediaSession.ts` plays
        // this stream through its anchor `<audio>` element, which is what
        // keeps the underlying `AudioContext` alive once the screen locks
        // (this class has no visibility/lock-state awareness of its own —
        // routing the real output through a genuinely-playing media
        // element is what earns that survival from the browser, not
        // anything this class does directly). Feature-detected: a runtime
        // without `createMediaStreamDestination` (some non-standard/old
        // `AudioContext` shim used in tests) falls through to the plain
        // path below instead of throwing.
        this.mediaStreamDest = this.ctx.createMediaStreamDestination();
        this.gainNode.connect(this.mediaStreamDest);
      } else {
        // Straight to the speakers — the plain, reliable, and (absent the
        // M9 flag above) still the DEFAULT path. An earlier revision
        // routed every engine through a `MediaStreamAudioDestinationNode`
        // unconditionally, so `player/mediaSession.ts` could play the
        // engine's real output through a hidden `<audio>` element and
        // thereby earn an OS media session — but Firefox grants NO media
        // session to a MediaStream-backed element (measured on this
        // machine; see that file's docstring), so on Firefox it cost the
        // media session it was meant to buy while adding a whole extra
        // node in the audio graph for nothing. That revision (`dd4cd57`)
        // moved everyone back to this path and the anchor element earned
        // the session instead. M9 (Chrome suspending the whole
        // `AudioContext` across a locked screen) restored the OTHER route
        // above, but only for the browsers measured/reported to need it —
        // this remains the default for everyone else, Firefox included.
        this.gainNode.connect(this.ctx.destination);
      }
    }
    return this.ctx;
  }

  /** The live `MediaStream` carrying this engine's actual audio output on
   * the M9 MediaStream route, or `null` if that route isn't active (the
   * plain `ctx.destination` route — the default — or no context created
   * yet). `player/mediaSession.ts`'s `setStream()` plays this through its
   * anchor `<audio>` element — see `_ensureCtx()`'s docstring for why. */
  getMediaStream(): MediaStream | null {
    return this.mediaStreamDest?.stream ?? null;
  }

  /** Master volume, 0-1 — applied to the current context's `GainNode`
   * immediately, and remembered so a context created later (e.g. after
   * `destroy()` + a fresh doc) starts at the same level. */
  setGain(v: number): void {
    this.gainValue = Math.min(1, Math.max(0, v));
    if (this.gainNode) this.gainNode.gain.value = this.gainValue;
  }

  /** Current seek generation — see the module docstring's "Seek
   * generations" section. Callers that kick off an async decode (the
   * `Prefetcher`, via `PlayerContext`) read this at request time and tag
   * the eventual `schedule()` call with it. */
  getGeneration(): number {
    return this.generation;
  }

  /** Prime the engine to start at `chunkId`/`offsetS` without playing —
   * used to restore a saved reading position on open. */
  primeAt(chunkId: string, offsetS: number): void {
    this.pendingStart = { chunkId, offsetS };
    this.lastKnown = { chunkId, offsetS };
  }

  /** Append a decoded chunk to the schedule, in document order. If the
   * engine isn't playing, this just queues the buffer for later. If the
   * engine is playing and waiting on exactly this chunk (as the pending
   * start/resume/seek target), playback (re)starts from it. Otherwise, if
   * already actively playing with nothing pending, the chunk is chained
   * onto the end of the running schedule. */
  schedule(chunk: EngineChunkRef, buffer: AudioBuffer, gapBeforeMs: number, generation?: number): void {
    if (this.entries.some((e) => e.chunkId === chunk.id)) {
      // Duplicate delivery for a chunk already in the schedule -- e.g. two
      // paths racing to redeliver the same already-decoded-but-undelivered
      // chunk after a seek (see PlayerContext's `onNeedChunk`, which reads
      // the cache before calling `Prefetcher.resetDeliveryAnchor` to avoid
      // this in the first place, but this guard is the last line of
      // defense). A second `schedule()` for the same chunk would push a
      // duplicate `Entry`, chain the same buffer to play again, overwrite
      // `timeline[chunkId]` (breaking the Highlighter for that chunk), and
      // confuse `_handleEnded`'s tail-of-`entries` check. A real re-seek
      // onto the same chunk doesn't hit this: `seekToChunk()` clears
      // `entries` first, so by the time `schedule()` is called again for it,
      // `entries` no longer holds it.
      console.debug(`AudioEngine.schedule: ignoring duplicate schedule for chunk ${chunk.id}`);
      return;
    }
    // Stale-generation guard -- see the module docstring's "Seek
    // generations" section. A delivery tagged with an older generation is
    // dropped UNLESS it's exactly what `pendingStart` is currently waiting
    // for (that's always kept live by the latest `seekToChunk()`, so
    // matching it proves current relevance regardless of when the
    // underlying fetch was requested -- otherwise a double-seek onto the
    // same still-loading chunk would stall forever).
    const matchesPending = this.pendingStart?.chunkId === chunk.id;
    if (generation !== undefined && generation !== this.generation && !matchesPending) {
      console.debug(
        `AudioEngine.schedule: dropping stale delivery for chunk ${chunk.id} ` +
          `(generation ${generation}, current ${this.generation})`,
      );
      return;
    }
    const entry: Entry = { chunkId: chunk.id, buffer, gapBeforeMs };
    this.entries.push(entry);

    if (!this.isPlaying) return;

    if (this.pendingStart && this.pendingStart.chunkId === chunk.id) {
      this._tryStartPending();
      return;
    }
    if (this.pendingStart) return; // still waiting on a different chunk

    // Actively playing, chaining forward.
    this._startEntry(entry, 0, false);
    this._setState("playing");
  }

  private _tryStartPending(): void {
    if (!this.pendingStart || !this.ctx) return;
    const target = this.pendingStart;
    const idx = this.entries.findIndex((e) => e.chunkId === target.chunkId);
    if (idx === -1) {
      this._setState("buffering");
      this.opts.onNeedChunk?.(target.chunkId);
      return;
    }
    this.timeline.clear();
    this.nextStart = this.ctx.currentTime + LEAD_S;
    this.pendingStart = null;
    for (let i = idx; i < this.entries.length; i++) {
      this._startEntry(this.entries[i], i === idx ? target.offsetS : 0, i === idx);
    }
    this._setState("playing");
  }

  private _startEntry(entry: Entry, innerOffsetS: number, isAnchor: boolean): void {
    const ctx = this._ensureCtx();
    const gapS = isAnchor ? 0 : entry.gapBeforeMs / 1000;
    // Never schedule into the past -- see the module docstring's
    // "Underruns" section. `nextStart` is where the schedule *believes*
    // the previous chunk ended; after a buffering stall that moment has
    // already gone by, and a source started with a `when` behind
    // `ctx.currentTime` sounds immediately and in full, so chaining off
    // the stale cursor would start this chunk on top of the one still
    // playing. Clamping re-anchors the cursor to the real clock, which
    // also keeps `timeline` (and so the Highlighter and
    // `currentPosition()`) honest about when this chunk is audible.
    const startAt = Math.max(this.nextStart + gapS, ctx.currentTime + LEAD_S);
    const source = ctx.createBufferSource();
    source.buffer = entry.buffer;
    source.connect(this.gainNode ?? ctx.destination);
    source.onended = () => this._handleEnded(entry.chunkId);
    source.start(startAt, innerOffsetS);
    entry.source = source;
    this.timeline.set(entry.chunkId, { ctxStart: startAt - innerOffsetS, duration: entry.buffer.duration });
    this.nextStart = startAt + (entry.buffer.duration - innerOffsetS);
  }

  private _handleEnded(chunkId: string): void {
    const idx = this.entries.findIndex((e) => e.chunkId === chunkId);
    if (idx === -1) return; // stale — entries were reset by a seek since
    if (idx !== this.entries.length - 1) return; // not the tail anymore
    if (!this.isPlaying) return;
    const more = this.opts.hasMoreAfter?.(chunkId) ?? false;
    if (more) {
      this._setState("buffering");
    } else {
      this.isPlaying = false;
      this._setState("ended");
    }
  }

  /** Lazily creates the `AudioContext` (per the plan: on first user
   * gesture) and (re)starts playback from `pendingStart`, or from the
   * first scheduled entry if nothing is pending yet. */
  play(): void {
    if (this.isPlaying && !this.pendingStart) {
      // Already actively playing with a live schedule -- a redundant
      // `play()` call (e.g. the OS media session's "play" action firing a
      // second time while already playing: some browsers/hardware do send
      // this) must be a no-op. Without this guard, falling through treats
      // "no pendingStart" as a cold start and rebuilds the ENTIRE schedule
      // from the very first ever scheduled chunk (`entries[0]`) via
      // `_tryStartPending()` -- while the currently-running sources are
      // never stopped, so the whole document plays over itself. See
      // `AudioEngine.test.ts`'s regression test for this exact scenario.
      return;
    }
    const ctx = this._ensureCtx();
    if (this.state === "ended") return; // caller should seek to restart

    this.isPlaying = true;

    if (!this.pendingStart) {
      if (this.entries.length === 0) {
        this._setState("loading");
        return;
      }
      this.pendingStart = { chunkId: this.entries[0].chunkId, offsetS: 0 };
    }

    // A still-suspended context (autoplay policy) is legal to schedule
    // against per spec, but doing so is more fragile in a real browser than
    // deferring the actual scheduling until resume() completes -- defer
    // `_tryStartPending()` until then instead of firing it immediately.
    if (ctx.state === "suspended" && typeof ctx.resume === "function") {
      void ctx.resume().then(() => {
        if (this.isPlaying) this._tryStartPending();
      });
      return;
    }
    this._tryStartPending();
  }

  /** Stops all sources and remembers the exact chunk/offset to resume
   * from — `entries` (already-decoded buffers) are kept so resuming needs
   * no network round-trip. */
  pause(): void {
    if (!this.isPlaying) {
      if (this.state !== "ended") this._setState("paused");
      return;
    }
    const pos = this.currentPosition();
    for (const e of this.entries) {
      if (e.source) {
        e.source.onended = null;
        try {
          e.source.stop();
        } catch {
          // already stopped/ended — fine
        }
        e.source = undefined;
      }
    }
    this.timeline.clear();
    this.isPlaying = false;
    if (pos) {
      this.pendingStart = pos;
      this.lastKnown = pos;
    }
    this._setState("paused");
  }

  /** Stops everything, clears the schedule, and marks `chunkId`/`offsetS`
   * as the new target — the caller must fetch/decode it and call
   * `schedule()`, at which point playback (if currently playing) resumes
   * from `offsetS` inside it. */
  seekToChunk(chunkId: string, offsetS: number): void {
    this.generation++;
    for (const e of this.entries) {
      if (e.source) {
        e.source.onended = null;
        try {
          e.source.stop();
        } catch {
          // already stopped/ended — fine
        }
        e.source = undefined;
      }
    }
    this.entries = [];
    this.timeline.clear();
    this.pendingStart = { chunkId, offsetS };
    this.lastKnown = { chunkId, offsetS };
    if (this.ctx) {
      this.nextStart = this.ctx.currentTime + LEAD_S;
    }
    if (this.isPlaying) {
      this._setState("seeking");
      this.opts.onNeedChunk?.(chunkId);
    } else {
      this._setState("paused");
      this.opts.onNeedChunk?.(chunkId);
    }
  }

  /** Current chunk + intra-chunk offset, derived from `ctx.currentTime`.
   * Falls back to the last known position while idle/paused/buffering
   * (nothing actively scheduled at `currentTime`). */
  currentPosition(): EnginePosition | null {
    if (this.pendingStart && !this.isPlaying) return { ...this.pendingStart };
    if (!this.ctx) return this.pendingStart ? { ...this.pendingStart } : this.lastKnown;
    const t = this.ctx.currentTime;
    for (const [chunkId, tl] of this.timeline) {
      if (t >= tl.ctxStart - EPS && t < tl.ctxStart + tl.duration + EPS) {
        const pos = { chunkId, offsetS: Math.max(0, t - tl.ctxStart) };
        this.lastKnown = pos;
        return pos;
      }
    }
    if (this.pendingStart) return { ...this.pendingStart };
    return this.lastKnown;
  }

  /** For the Highlighter: the recorded `{ctxStart, duration}` for a
   * chunk, if it has (or had) an active scheduled source. */
  getChunkTiming(chunkId: string): ChunkTiming | undefined {
    return this.timeline.get(chunkId);
  }

  /** `ctx.currentTime`, or 0 before the context exists. */
  now(): number {
    return this.ctx?.currentTime ?? 0;
  }

  isCtxCreated(): boolean {
    return this.ctx !== null;
  }

  /** Full teardown — stop everything and close the context (doc switch /
   * unmount). Safe to call even if `play()` was never invoked. */
  destroy(): void {
    this.generation++;
    for (const e of this.entries) {
      if (e.source) {
        e.source.onended = null;
        try {
          e.source.stop();
        } catch {
          // ignore
        }
      }
    }
    this.entries = [];
    this.timeline.clear();
    this.isPlaying = false;
    this.pendingStart = null;
    if (this.ctx && typeof this.ctx.close === "function") {
      void this.ctx.close();
    }
    this.ctx = null;
    this.gainNode = null;
    this.mediaStreamDest = null;
    this._setState("idle");
  }
}
