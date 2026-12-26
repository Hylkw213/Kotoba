/** Where a book's translation stands, in words. */
import type { ReferenceState } from "../api/learning";
import { languageName, primaryLanguage } from "./language";
import { looksWrong } from "./learningPair";

export const STAGES = { downloading: "Downloading the model", matching: "Matching the sentences", translating: "Translating" };

/** One line on where a book's reference text stands. */
export function referenceStatusText(r: ReferenceState): string {
  const what =
    r.kind === "edition"
      ? `With “${r.reference_title ?? "a deleted book"}” (${languageName(r.language)})`
      : `Machine translation into ${languageName(r.language)}`;
  if (r.status === "failed") return `${what}: it failed.`;
  if (r.status === "waiting") return `${what}: next in line.`;
  if (r.status === "running") {
    return `${what}: ${(r.stage ? STAGES[r.stage] : "Starting").toLowerCase()}${r.pct != null ? `, ${Math.floor(r.pct)}%` : ""}.`;
  }
  if (looksWrong(r)) return `${what}. Only ${Math.round(r.covered! * 100)}% of the sentences matched. Is it the same book, and all of it?`;
  return r.kind === "edition" && r.covered != null ? `${what}. ${percent(r.covered)}% of the sentences matched.` : `${what}.`;
}

/** Not 100% while a sentence is missing. */
const percent = (covered: number) => (covered < 1 ? Math.min(99, Math.round(covered * 100)) : 100);

/** For a book's card: what is learned with it, and where its translation
 * stands: "Spanish with English". */
export function learningLine(language: string | null | undefined, r: ReferenceState | null): string {
  const own = language ? languageName(primaryLanguage(language)!) : null;
  const status = r ? shortStatus(r) : "no translation";
  if (!own) return status[0].toUpperCase() + status.slice(1);
  return status.startsWith("with ") ? `${own} ${status}` : `${own}, ${status}`;
}

function shortStatus(r: ReferenceState): string {
  if (r.status === "failed") return "translation failed";
  if (r.status === "waiting") return "next in line";
  if (r.status === "running") {
    const stage = r.stage === "downloading" ? "downloading" : r.stage === "matching" ? "matching" : r.stage === "translating" ? "translating" : "starting";
    return `${stage}${r.pct != null ? ` ${Math.floor(r.pct)}%` : "…"}`;
  }
  if (r.kind === "translation") return `with machine ${languageName(r.language)}`;
  if (looksWrong(r)) return `only ${Math.round(r.covered! * 100)}% matched`;
  return `with ${languageName(r.language)}`;
}
