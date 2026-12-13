import { describe, expect, it } from "vitest";
import type { Engine } from "../api/types";
import {
  languageMismatch,
  languageName,
  languageVoiceRows,
  otherChapterLanguage,
  primaryLanguage,
  sameLanguage,
} from "./language";

const engines = [
  {
    id: "kokoro",
    voices: [
      { id: "af_heart", name: "Heart", language: "en-US", language_label: "American English" },
      { id: "bf_alice", name: "Alice", language: "en-GB", language_label: "British English" },
      { id: "ef_dora", name: "Dora", language: "es", language_label: "Spanish" },
      { id: "legacy", name: "Old" },
    ],
  },
] as unknown as Engine[];

describe("language helpers", () => {
  it("compares by primary subtag", () => {
    expect(primaryLanguage("pt-BR")).toBe("pt");
    expect(primaryLanguage("en_GB")).toBe("en");
    expect(primaryLanguage(null)).toBeNull();
    expect(sameLanguage("en-GB", "en")).toBe(true);
    expect(sameLanguage("es", "en")).toBe(false);
    expect(sameLanguage(null, null)).toBe(false);
  });

  it("treats Norwegian nb/nn as the models' no", () => {
    expect(primaryLanguage("nb-NO")).toBe("no");
    expect(sameLanguage("nn", "no")).toBe(true);
  });

  it("names languages in English, falling back to the tag", () => {
    expect(languageName("es")).toBe("Spanish");
    expect(languageName("not a tag!")).toBe("not a tag!");
  });

  it("reports a mismatch only when both sides are known and differ", () => {
    const doc = { engine_id: "kokoro", voice_id: "af_heart" };
    expect(languageMismatch({ ...doc, language: "es" }, engines)).toEqual({
      docLanguage: "es",
      voiceLabel: "American English",
      hasVoice: true,
    });
    // Dutch: a mismatch, but no engine has a Dutch voice to offer.
    expect(languageMismatch({ ...doc, language: "nl" }, engines)).toMatchObject({ docLanguage: "nl", hasVoice: false });
    expect(languageMismatch({ ...doc, language: "en" }, engines)).toBeNull();
    expect(languageMismatch({ ...doc, voice_id: "bf_alice", language: "en-US" }, engines)).toBeNull();
    expect(languageMismatch({ ...doc, language: null }, engines)).toBeNull();
    expect(languageMismatch({ ...doc, voice_id: "gone", language: "es" }, engines)).toBeNull();
    // A voice without a language field counts as English, like the wire default.
    expect(languageMismatch({ ...doc, voice_id: "legacy", language: "en" }, engines)).toBeNull();
  });
});

describe("otherChapterLanguage", () => {
  it("marks only known chapters in another language", () => {
    expect(otherChapterLanguage("es", "en")).toBe("es");
    expect(otherChapterLanguage("en", "en-GB")).toBeNull();
    expect(otherChapterLanguage(null, "en")).toBeNull();
    expect(otherChapterLanguage(undefined, "en")).toBeNull();
    expect(otherChapterLanguage("es", null)).toBeNull();
  });
});

describe("languageVoiceRows", () => {
  const engine = {
    id: "kokoro",
    voices: [
      { id: "af_heart", name: "Heart", language: "en-US", language_label: "American English" },
      { id: "bf_emma", name: "Emma", language: "en-GB", language_label: "British English" },
      { id: "pf_dora", name: "Dora", language: "pt-BR", language_label: "Brazilian Portuguese" },
      { id: "ef_dora", name: "Dora", language: "es", language_label: "Spanish", installed: false },
    ],
  } as unknown as Engine;

  it("leaves out the default voice's language and sorts by label", () => {
    const rows = languageVoiceRows(engine, "af_heart");
    expect(rows.map((r) => [r.language, r.label])).toEqual([
      ["pt", "Brazilian Portuguese"],
      ["es", "Spanish"],
    ]);
    expect(rows[1].voices).toEqual([]); // not installed
  });

  it("merges language variants under the language's name", () => {
    const rows = languageVoiceRows(engine, "pf_dora");
    expect(rows.find((r) => r.language === "en")).toMatchObject({ label: "English" });
    expect(rows.find((r) => r.language === "en")!.voices.map((v) => v.id)).toEqual(["af_heart", "bf_emma"]);
  });

  it("keeps a chosen voice listed even when it is not installed", () => {
    const rows = languageVoiceRows(engine, "af_heart", { es: "ef_dora" });
    expect(rows.find((r) => r.language === "es")!.voices.map((v) => v.id)).toEqual(["ef_dora"]);
  });
});
