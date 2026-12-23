import { describe, expect, it } from "vitest";
import type { Engine } from "../api/types";
import {
  languageMismatch,
  languageName,
  chosenVoices,
  spokenLanguages,
  withChosenVoice,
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

describe("spokenLanguages", () => {
  const kokoro = {
    id: "kokoro",
    voices: [
      { id: "af_heart", name: "Heart", language: "en-US", language_label: "American English" },
      { id: "bf_emma", name: "Emma", language: "en-GB", language_label: "British English" },
      { id: "pf_dora", name: "Dora", language: "pt-BR", language_label: "Brazilian Portuguese" },
      { id: "ef_dora", name: "Dora", language: "es", language_label: "Spanish", installed: false },
    ],
  } as unknown as Engine;
  const zonos = { id: "zonos", voices: [{ id: "nl_Anna", name: "Anna", language: "nl", language_label: "Dutch" }, { id: "es_Lucia", name: "Lucia", language: "es", language_label: "Spanish" }] } as unknown as Engine;

  it("lists every language, English included, by label, across engines", () => {
    const rows = spokenLanguages([kokoro, zonos]);
    expect(rows.map((r) => [r.language, r.label])).toEqual([
      ["pt", "Brazilian Portuguese"],
      ["nl", "Dutch"],
      ["en", "English"],
      ["es", "Spanish"],
    ]);
    expect(rows.find((r) => r.language === "en")!.engines[0].voices.map((v) => v.id)).toEqual(["af_heart", "bf_emma"]);
    expect(rows.find((r) => r.language === "es")!.engines.map((e) => e.engine.id)).toEqual(["kokoro", "zonos"]);
  });
});

describe("chosenVoices / withChosenVoice", () => {
  it("reads one voice per language, the default engine's first", () => {
    const got = chosenVoices({ zonos: { es: "es_Lucia", nl: "nl_Anna" }, kokoro: { es: "ef_dora" } }, "kokoro");
    expect(got.get("es")).toEqual({ engineId: "kokoro", voiceId: "ef_dora" });
    expect(got.get("nl")).toEqual({ engineId: "zonos", voiceId: "nl_Anna" });
  });

  it("sets a language on one engine and takes it off the others; null goes back to automatic", () => {
    const start = { kokoro: { es: "ef_dora", pt: "pf_dora" }, zonos: { es: "es_Lucia" } };
    expect(withChosenVoice(start, "es", { engineId: "zonos", voiceId: "es_Lucia" })).toEqual({
      kokoro: { pt: "pf_dora" },
      zonos: { es: "es_Lucia" },
    });
    expect(withChosenVoice(start, "es", null)).toEqual({ kokoro: { pt: "pf_dora" } });
    expect(withChosenVoice({}, "en", { engineId: "kokoro", voiceId: "bf_emma" })).toEqual({ kokoro: { en: "bf_emma" } });
  });
});
