import { describe, expect, it } from "vitest";
import {
  ListeningSessionTracker,
  MIN_SESSION_S,
  SESSION_FLUSH_MS,
  SESSION_GAP_MS,
  type SessionPayload,
  type SessionSample,
} from "./listeningSessions";

function setup() {
  const sent: SessionPayload[] = [];
  let n = 0;
  const t = new ListeningSessionTracker({ newId: () => `id-${++n}`, send: (p) => sent.push(p) });
  let now = 1_000_000;
  const play = (over: Partial<SessionSample> = {}): SessionSample => ({
    docId: "a", playing: true, ended: false, sentenceId: "b0:s0", speed: 1, ...over,
  });
  const pause = (over: Partial<SessionSample> = {}) => play({ playing: false, ...over });
  /** Feed `seconds` of the same sample, one per second. */
  const run = (s: SessionSample, seconds: number) => {
    for (let i = 0; i < seconds; i++) {
      now += 1000;
      t.update(s, now);
    }
  };
  return { t, sent, run, play, pause, at: () => now, advance: (ms: number) => (now += ms) };
}

describe("ListeningSessionTracker", () => {
  it("counts wall-clock listening and content time at speed", () => {
    const h = setup();
    h.t.update(h.play({ speed: 2 }), h.at());
    h.run(h.play({ speed: 2 }), 30);
    h.run(h.pause(), 1);
    const last = h.sent.at(-1)!;
    expect(last.listened_s).toBe(30);
    expect(last.content_s).toBe(60);
    expect(last.document_id).toBe("a");
    expect(last.device).toBe("desktop");
  });

  it("flushes once a minute and on pause, always with the same id", () => {
    const h = setup();
    h.t.update(h.play(), h.at());
    h.run(h.play(), SESSION_FLUSH_MS / 1000 + 1);
    expect(h.sent).toHaveLength(1);
    expect(h.sent[0].listened_s).toBeGreaterThanOrEqual(60);
    h.run(h.play(), 10);
    h.run(h.pause(), 1);
    expect(h.sent).toHaveLength(2);
    expect(new Set(h.sent.map((p) => p.id)).size).toBe(1);
    expect(h.sent[1].listened_s).toBeGreaterThan(h.sent[0].listened_s);
  });

  it("a short pause continues the same session; a long one starts a new one", () => {
    const h = setup();
    h.t.update(h.play(), h.at());
    h.run(h.play(), 20);
    h.run(h.pause(), 60);
    h.run(h.play(), 20);
    h.run(h.pause(), 1);
    expect(new Set(h.sent.map((p) => p.id)).size).toBe(1);
    expect(h.sent.at(-1)!.listened_s).toBe(39);

    h.run(h.pause(), SESSION_GAP_MS / 1000 + 1);
    h.run(h.play(), 20);
    h.run(h.pause(), 1);
    expect(new Set(h.sent.map((p) => p.id)).size).toBe(2);
    expect(h.sent.at(-1)!.listened_s).toBe(19);
  });

  it("ended_at is when playback last ran, not when the gap expired", () => {
    const h = setup();
    h.t.update(h.play(), h.at());
    h.run(h.play(), 30);
    const stoppedAt = h.at();
    h.run(h.pause(), SESSION_GAP_MS / 1000 + 5);
    expect(new Date(h.sent.at(-1)!.ended_at).getTime()).toBe(stoppedAt);
  });

  it("a book switch ends the session and starts another", () => {
    const h = setup();
    h.t.update(h.play(), h.at());
    h.run(h.play(), 20);
    h.run(h.play({ docId: "b", sentenceId: "b1:s0" }), 20);
    h.run(h.pause({ docId: "b" }), 1);
    const byDoc = new Map(h.sent.map((p) => [p.document_id, p]));
    expect(byDoc.get("a")!.listened_s).toBe(20);
    expect(byDoc.get("b")!.listened_s).toBe(19);
    expect(byDoc.get("a")!.id).not.toBe(byDoc.get("b")!.id);
  });

  it("drops blips shorter than the minimum", () => {
    const h = setup();
    h.t.update(h.play(), h.at());
    h.run(h.play(), MIN_SESSION_S - 2);
    h.run(h.pause(), SESSION_GAP_MS / 1000 + 5);
    expect(h.sent).toHaveLength(0);
  });

  it("reaching the end flags the session and closes it", () => {
    const h = setup();
    h.t.update(h.play(), h.at());
    h.run(h.play({ sentenceId: "b9:s9" }), 30);
    h.run(h.pause({ ended: true, sentenceId: "b9:s9" }), 1);
    const last = h.sent.at(-1)!;
    expect(last.reached_end).toBe(true);
    expect(last.start_sentence_id).toBe("b0:s0");
    expect(last.end_sentence_id).toBe("b9:s9");
    h.run(h.play(), 20); // restarting makes a fresh session
    h.run(h.pause(), 1);
    expect(h.sent.at(-1)!.id).not.toBe(last.id);
    expect(h.sent.at(-1)!.reached_end).toBe(false);
  });

  it("endNow (sleep timer / app close) flushes immediately", () => {
    const h = setup();
    h.t.update(h.play(), h.at());
    h.run(h.play(), 12);
    h.t.endNow(h.at());
    expect(h.sent.at(-1)!.listened_s).toBe(12);
    const n = h.sent.length;
    h.t.endNow(h.at());
    expect(h.sent).toHaveLength(n); // nothing live: no repeat
  });

  it("caps a huge gap between samples (suspend, throttled timer)", () => {
    const h = setup();
    h.t.update(h.play(), h.at());
    h.advance(3 * 3600_000);
    h.t.update(h.play(), h.at());
    h.t.endNow(h.at());
    expect(h.sent.at(-1)!.listened_s).toBe(30);
  });
});
