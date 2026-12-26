import type { Document, Engine } from "../api/types";

type Voice = Engine["voices"][number];

/** Codes the voice models call by another code (a Norwegian EPUB says
 * "nb"/"nn", the models "no"); same table as the api's doc_language.py. */
const ALIASES: Record<string, string> = { nb: "no", nn: "no", iw: "he" };

/** "pt-BR" -> "pt", "nb" -> "no"; null/"" -> null. Languages are compared by this alone:
 * an English book read by a British voice is not a mismatch (same rule as
 * the api's `app/services/doc_language.py`). */
export function primaryLanguage(tag: string | null | undefined): string | null {
  if (!tag) return null;
  const p = tag.replace("_", "-").split("-")[0].toLowerCase() || null;
  return p ? (ALIASES[p] ?? p) : null;
}

export function sameLanguage(a: string | null | undefined, b: string | null | undefined): boolean {
  const pa = primaryLanguage(a);
  return pa !== null && pa === primaryLanguage(b);
}

/** Whether a text starts with Chinese or Japanese writing: its characters are
 * twice as wide and take longer to say, for estimates. */
export function startsInCjk(text: string): boolean {
  return /[\u3040-\u30ff\u3400-\u9fff]/.test(text.slice(0, 12));
}

/** A voice's language, defaulted like the wire schema does for a voice
 * that predates the field. */
export function voiceLanguage(voice: Voice): string {
  return voice.language || "en-US";
}

/** "es" -> "Spanish", "pt-BR" -> "Brazilian Portuguese"; the tag itself
 * when the runtime doesn't know it. */
export function languageName(tag: string): string {
  try {
    return new Intl.DisplayNames(["en"], { type: "language" }).of(tag) ?? tag;
  } catch {
    return tag;
  }
}

/** A chapter's language when it is known and differs from the book's
 * (null otherwise): what the chapter list marks. */
export function otherChapterLanguage(
  chapterLanguage: string | null | undefined,
  docLanguage: string | null | undefined,
): string | null {
  if (!chapterLanguage || !docLanguage || sameLanguage(chapterLanguage, docLanguage)) return null;
  return chapterLanguage;
}

/** Languages Kotoba can detect (textpipe's language.py); "Edit details"
 * offers these plus whatever the voices speak. */
const KNOWN_LANGUAGES =
  "bg ca cs da de el en es fi fr gl he hi it ja ko nl no pl pt ro ru sv sw th tr uk zh".split(" ");

/** `{code, name}` per language to choose from, by name. `extra`: tags that
 * must be in the list (the book's own). */
export function languageChoices(engines: Engine[], extra: (string | null | undefined)[]): { code: string; name: string }[] {
  const codes = new Set(KNOWN_LANGUAGES);
  for (const e of engines) for (const v of e.voices) codes.add(primaryLanguage(voiceLanguage(v)) ?? "en");
  for (const tag of extra) if (tag) codes.add(tag);
  return [...codes].map((code) => ({ code, name: languageName(code) })).sort((a, b) => a.name.localeCompare(b.name));
}

export interface LanguageMismatch {
  /** The book's language tag, e.g. "es". */
  docLanguage: string;
  /** The current voice's `language_label`, e.g. "American English". */
  voiceLabel: string;
  /** Whether any engine has a voice in the book's language at all
   * (installed or not). False for e.g. a Dutch book with Kokoro: nothing
   * to switch to, so the player doesn't nag about it. */
  hasVoice: boolean;
}

/** The book's detected language differs from what its current voice
 * speaks, or null when they match or either side is unknown (no detected
 * language, engine/voice not in `engines` yet). */
export function languageMismatch(doc: Pick<Document, "language" | "engine_id" | "voice_id">, engines: Engine[]): LanguageMismatch | null {
  if (!doc.language) return null;
  const voice = engines.find((e) => e.id === doc.engine_id)?.voices.find((v) => v.id === doc.voice_id);
  if (!voice || sameLanguage(voiceLanguage(voice), doc.language)) return null;
  const docLanguage = doc.language;
  const hasVoice = engines.some((e) => e.voices.some((v) => sameLanguage(voiceLanguage(v), docLanguage)));
  return { docLanguage, voiceLabel: voice.language_label || "English", hasVoice };
}

export interface SpokenLanguage {
  /** Primary language subtag, the `preferred_voices` key ("es"). */
  language: string;
  /** "Spanish", or the engines' own label when they have one variant only
   * ("Brazilian Portuguese"). */
  label: string;
  /** Per engine, its voices in that language, in the engine's order. */
  engines: { engine: Engine; voices: Voice[] }[];
}

/** Every language `engines` have voices for, English included, by label:
 * what Settings' "Voice per language" offers. */
export function spokenLanguages(engines: Engine[]): SpokenLanguage[] {
  const byLanguage = new Map<string, { labels: Set<string>; engines: Map<Engine, Voice[]> }>();
  for (const engine of engines) {
    for (const v of engine.voices) {
      const key = primaryLanguage(voiceLanguage(v));
      if (!key) continue;
      let entry = byLanguage.get(key);
      if (!entry) byLanguage.set(key, (entry = { labels: new Set(), engines: new Map() }));
      entry.labels.add(v.language_label || languageName(key));
      entry.engines.set(engine, [...(entry.engines.get(engine) ?? []), v]);
    }
  }
  return [...byLanguage]
    .map(([language, { labels, engines: per }]) => ({
      language,
      label: labels.size === 1 ? [...labels][0] : languageName(language),
      engines: [...per].map(([engine, voices]) => ({ engine, voices })),
    }))
    .sort((a, b) => a.label.localeCompare(b.label));
}

export type PreferredVoices = Record<string, Record<string, string>>;

/** The voice chosen per language in `preferred` ({ engine: { language:
 * voice } }), one per language: `firstEngine`'s when several engines have
 * one (settings from before Settings kept one per language). */
export function chosenVoices(
  preferred: PreferredVoices,
  firstEngine: string | null,
): Map<string, { engineId: string; voiceId: string }> {
  const out = new Map<string, { engineId: string; voiceId: string }>();
  const ids = Object.keys(preferred).sort((a, b) => Number(b === firstEngine) - Number(a === firstEngine));
  for (const engineId of ids) {
    for (const [language, voiceId] of Object.entries(preferred[engineId] ?? {})) {
      if (!out.has(language)) out.set(language, { engineId, voiceId });
    }
  }
  return out;
}

/** `preferred` with `language` set to `choice` on its engine and taken off
 * every other engine (null: back to automatic). Empty engines are dropped. */
export function withChosenVoice(
  preferred: PreferredVoices,
  language: string,
  choice: { engineId: string; voiceId: string } | null,
): PreferredVoices {
  const out: PreferredVoices = {};
  for (const [engineId, byLanguage] of Object.entries(preferred)) {
    const rest = Object.fromEntries(Object.entries(byLanguage).filter(([l]) => l !== language));
    if (Object.keys(rest).length) out[engineId] = rest;
  }
  if (choice) out[choice.engineId] = { ...out[choice.engineId], [language]: choice.voiceId };
  return out;
}
