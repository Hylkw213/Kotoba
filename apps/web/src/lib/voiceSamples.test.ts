import { describe, expect, it } from "vitest";
import type { Engine } from "../api/types";
import { modelVoices, sampleUrlFor } from "./voiceSamples";

const index = {
  kokoro: [
    { id: "af_heart", name: "Heart", language: "en-US" },
    { id: "bf_emma", name: "Emma", language: "en-GB" },
    { id: "ef_dora", name: "Dora", language: "es" },
  ],
} as Record<string, Engine["voices"]>;

describe("voiceSamples", () => {
  it("lists shipped voices, the engine's own version first, then the user's mixes", () => {
    const engine = {
      voices: [
        { id: "af_heart", name: "Heart", language: "en-US", description: "Running" },
        { id: "af_mix_1", name: "My mix", language: "en-US", blend: [{ voice: "af_heart", weight: 1 }], installed: true },
      ],
    } as Engine;
    expect(modelVoices(engine, index, "kokoro", "en").map((v) => v.id)).toEqual(["af_heart", "bf_emma", "af_mix_1"]);
    expect(modelVoices(engine, index, "kokoro", "en")[0].description).toBe("Running");
    expect(modelVoices(undefined, index, "kokoro", "es").map((v) => v.id)).toEqual(["ef_dora"]);
    expect(modelVoices(undefined, index, "kokoro", null)).toHaveLength(3);
    expect(modelVoices(undefined, {}, "zonos", "nl")).toEqual([]);
  });

  it("has a sample only for shipped voices", () => {
    expect(sampleUrlFor(index, "kokoro", "bf_emma")).toMatch(/voice-samples\/kokoro\/bf_emma\.opus$/);
    expect(sampleUrlFor(index, "kokoro", "af_mix_1")).toBeNull();
  });
});
