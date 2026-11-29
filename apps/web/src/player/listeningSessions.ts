/** Listening sessions for the stats view (listening-features-plan item 9):
 * pure logic, no React or fetch. `ListeningSessionTracker` is fed one
 * `Sample` of player state (on every store change and once a second) and
 * posts a growing `SessionPayload` through `send`; the api upserts by `id`,
 * so re-posting the same session never double counts.
 *
 * A session is "a stretch of listening to one book":
 *  - it ends after the player has been paused for more than `SESSION_GAP_MS`
 *    (2 min), when the open book changes, when playback reaches the end of
 *    the book, on `endNow()` (the sleep timer), and on `close()` (app close);
 *  - it is re-posted every `SESSION_FLUSH_MS` while playing and when playback
 *    pauses, so a crash loses at most a minute;
 *  - `listened_s` is wall-clock playing time, `content_s` is that time times
 *    the playback speed ("1 h at 2x = 2 h of book");
 *  - anything under `MIN_SESSION_S` is never posted (an accidental tap). */

export const SESSION_GAP_MS = 2 * 60_000;
export const SESSION_FLUSH_MS = 60_000;
export const MIN_SESSION_S = 5;
/** One sample can add at most this much listening: a suspended laptop or a
 * throttled timer must not turn into hours of "listening". */
export const MAX_TICK_MS = 30_000;

export interface SessionPayload {
  id: string;
  document_id: string;
  device: "desktop";
  started_at: string;
  ended_at: string;
  listened_s: number;
  content_s: number;
  start_sentence_id: string | null;
  end_sentence_id: string | null;
  reached_end: boolean;
}

export interface SessionSample {
  docId: string | null;
  /** The player is actually producing sound (not buffering/seeking/paused). */
  playing: boolean;
  /** Playback ran off the end of the book. */
  ended: boolean;
  sentenceId: string | null;
  /** Playback speed multiplier; content time advances at this rate. */
  speed: number;
}

interface Live {
  id: string;
  docId: string;
  startedMs: number;
  lastActiveMs: number;
  /** Time of the previous playing sample; null while not playing. */
  lastTickMs: number | null;
  pausedAtMs: number | null;
  listenedS: number;
  contentS: number;
  startSentence: string | null;
  endSentence: string | null;
  reachedEnd: boolean;
  lastSentMs: number;
  dirty: boolean;
}

export interface TrackerDeps {
  newId: () => string;
  send: (payload: SessionPayload, opts?: { keepalive?: boolean }) => void;
}

export class ListeningSessionTracker {
  private cur: Live | null = null;

  constructor(private readonly deps: TrackerDeps) {}

  update(s: SessionSample, nowMs: number): void {
    if (this.cur && s.docId !== this.cur.docId) this.end(nowMs); // book switch
    const cur = this.cur;

    if (s.playing && s.docId) {
      const live = cur ?? this.start(s.docId, nowMs);
      live.pausedAtMs = null;
      if (live.lastTickMs !== null) {
        const dt = Math.min(Math.max(nowMs - live.lastTickMs, 0), MAX_TICK_MS) / 1000;
        live.listenedS += dt;
        live.contentS += dt * (s.speed > 0 ? s.speed : 1);
      }
      live.lastTickMs = nowMs;
      live.lastActiveMs = nowMs;
      if (s.sentenceId) {
        live.startSentence ??= s.sentenceId;
        live.endSentence = s.sentenceId;
      }
      live.dirty = true;
      if (nowMs - live.lastSentMs >= SESSION_FLUSH_MS) this.flush(live, nowMs);
      return;
    }

    if (!cur) return;
    if (cur.lastTickMs !== null) {
      // Just stopped playing: remember when, and save what we have.
      cur.lastTickMs = null;
      cur.pausedAtMs = nowMs;
      if (s.ended) cur.reachedEnd = true;
      this.flush(cur, nowMs);
    }
    if (s.ended && s.docId === cur.docId) {
      cur.reachedEnd = true;
      cur.dirty = true;
      this.end(nowMs);
    } else if (cur.pausedAtMs !== null && nowMs - cur.pausedAtMs > SESSION_GAP_MS) {
      this.end(nowMs);
    }
  }

  /** Ends the running session now (the sleep timer fired, the app closes). */
  endNow(nowMs: number, opts?: { keepalive?: boolean }): void {
    this.end(nowMs, opts);
  }

  private start(docId: string, nowMs: number): Live {
    return (this.cur = {
      id: this.deps.newId(),
      docId,
      startedMs: nowMs,
      lastActiveMs: nowMs,
      lastTickMs: null,
      pausedAtMs: null,
      listenedS: 0,
      contentS: 0,
      startSentence: null,
      endSentence: null,
      reachedEnd: false,
      lastSentMs: nowMs,
      dirty: false,
    });
  }

  private end(nowMs: number, opts?: { keepalive?: boolean }): void {
    const cur = this.cur;
    if (!cur) return;
    this.cur = null;
    if (cur.dirty) this.flush(cur, nowMs, opts);
  }

  private flush(cur: Live, nowMs: number, opts?: { keepalive?: boolean }): void {
    if (cur.listenedS < MIN_SESSION_S) return;
    cur.lastSentMs = nowMs;
    cur.dirty = false;
    this.deps.send(
      {
        id: cur.id,
        document_id: cur.docId,
        device: "desktop",
        started_at: new Date(cur.startedMs).toISOString(),
        ended_at: new Date(cur.lastActiveMs).toISOString(),
        listened_s: round1(cur.listenedS),
        content_s: round1(cur.contentS),
        start_sentence_id: cur.startSentence,
        end_sentence_id: cur.endSentence,
        reached_end: cur.reachedEnd,
      },
      opts,
    );
  }
}

const round1 = (n: number) => Math.round(n * 10) / 10;
