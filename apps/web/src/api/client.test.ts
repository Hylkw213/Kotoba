/** `audioUrl`'s M8 contract: the `s` query param is ALWAYS `1.0`,
 * regardless of what `settings.s` (the document's configured speed) is --
 * see `PLAYBACK_AUDIO_SPEED`'s docstring in `client.ts`. This is what
 * collapses the `(engine, voice, speed)` cache key down to `(engine,
 * voice)` for playback (`Prefetcher`). */
import { afterEach, describe, expect, it, vi } from "vitest";
import { audioUrl, getDocument, listDocuments, PLAYBACK_AUDIO_SPEED, TIMEOUT_MESSAGE } from "./client";

describe("audioUrl", () => {
  it("always requests s=1.0, whatever the document's configured speed", () => {
    expect(PLAYBACK_AUDIO_SPEED).toBe(1.0);

    const atDefault = audioUrl("doc-1", "c0", { e: "kokoro", v: "af_heart", s: 1.0 }, "opus");
    const at1_5x = audioUrl("doc-1", "c0", { e: "kokoro", v: "af_heart", s: 1.5 }, "opus");
    const at2xString = audioUrl("doc-1", "c0", { e: "kokoro", v: "af_heart", s: "2.0" }, "json");

    expect(atDefault).toBe("/api/docs/doc-1/audio/c0.opus?e=kokoro&v=af_heart&s=1.0");
    expect(at1_5x).toBe(atDefault); // identical -- speed drops out of the URL entirely
    expect(at2xString).toBe("/api/docs/doc-1/audio/c0.json?e=kokoro&v=af_heart&s=1.0");
  });

  it("still passes engine/voice through untouched", () => {
    const url = audioUrl("doc-2", "c7", { e: "fake-a", v: "some-voice", s: 1.75 }, "opus");
    expect(url).toBe("/api/docs/doc-2/audio/c7.opus?e=fake-a&v=some-voice&s=1.0");
  });

  it("emits .webm for the MediaSource-compatible route (M10.1/M10.3)", () => {
    const url = audioUrl("doc-1", "c0", { e: "kokoro", v: "af_heart", s: 1.0 }, "webm");
    expect(url).toBe("/api/docs/doc-1/audio/c0.webm?e=kokoro&v=af_heart&s=1.0");
    // Same speed-collapsing behavior as .opus/.json -- the document's
    // configured speed never reaches the URL.
    const at1_5x = audioUrl("doc-1", "c0", { e: "kokoro", v: "af_heart", s: 1.5 }, "webm");
    expect(at1_5x).toBe(url);
  });
});

describe("an answer that breaks off halfway", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  const answer = (text: () => Promise<string>) => ({ ok: true, status: 200, text }) as Response;

  it("is a failure, not an empty answer", async () => {
    vi.stubGlobal("fetch", async () => answer(() => Promise.reject(new TypeError("network error"))));
    await expect(listDocuments()).rejects.toThrow("network error");
    vi.stubGlobal("fetch", async () => answer(async () => '[{"id":'));
    await expect(listDocuments()).rejects.toThrow(SyntaxError);
  });

  it("times out when it stalls", async () => {
    vi.useFakeTimers();
    vi.stubGlobal("fetch", async (_: string, init: RequestInit) =>
      answer(() => new Promise((_, reject) => init.signal!.addEventListener("abort", () => reject(new DOMException("aborted", "AbortError"))))));
    const opened = expect(getDocument("d")).rejects.toThrow(TIMEOUT_MESSAGE);
    await vi.advanceTimersByTimeAsync(31_000);
    await opened;
  });
});
