/** `audioUrl`'s M8 contract: the `s` query param is ALWAYS `1.0`,
 * regardless of what `settings.s` (the document's configured speed) is --
 * see `PLAYBACK_AUDIO_SPEED`'s docstring in `client.ts`. This is what
 * collapses the `(engine, voice, speed)` cache key down to `(engine,
 * voice)` for both real playback (`Prefetcher`) and offline downloads
 * (`mobile/offline/download.ts`'s `chunkAudioPaths`, which calls this same
 * function). */
import { describe, expect, it } from "vitest";
import { audioUrl, PLAYBACK_AUDIO_SPEED } from "./client";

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
    const url = audioUrl("doc-2", "c7", { e: "chatterbox", v: "some-voice", s: 1.75 }, "opus");
    expect(url).toBe("/api/docs/doc-2/audio/c7.opus?e=chatterbox&v=some-voice&s=1.0");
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
