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

export interface LanguageVoiceRow {
  /** Primary language subtag, the `preferred_voices` key ("es"). */
  language: string;
  /** "Spanish", or the engine's own label when it has one variant only
   * ("Brazilian Portuguese"). */
  label: string;
  /** The engine's voices in that language that can be chosen: installed
   * presets and blends (plus `chosen` even when not installed). */
  voices: Voice[];
}

/** One row per language `engine` has voices for, for Settings' "voice per
 * language" choice -- leaving out the default voice's own language (books
 * in it keep the default voice). Ordered by label. */
export function languageVoiceRows(
  engine: Engine,
  defaultVoiceId: string | null,
  chosen: Record<string, string> = {},
): LanguageVoiceRow[] {
  const defaultVoice = engine.voices.find((v) => v.id === defaultVoiceId);
  const skip = defaultVoice ? primaryLanguage(voiceLanguage(defaultVoice)) : null;
  const byLanguage = new Map<string, Voice[]>();
  for (const v of engine.voices) {
    const key = primaryLanguage(voiceLanguage(v));
    if (!key || key === skip) continue;
    byLanguage.set(key, [...(byLanguage.get(key) ?? []), v]);
  }
  const rows: LanguageVoiceRow[] = [];
  for (const [language, all] of byLanguage) {
    const labels = new Set(all.map((v) => v.language_label || languageName(language)));
    const label = labels.size === 1 ? [...labels][0] : languageName(language);
    const voices = all.filter((v) => v.installed !== false || v.id === chosen[language]);
    rows.push({ language, label, voices });
  }
  return rows.sort((a, b) => a.label.localeCompare(b.label));
}
