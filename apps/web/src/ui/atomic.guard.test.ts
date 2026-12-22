/**
 * Keeps the web app atomic (docs/ui-atomic-design.md): shared looks and
 * behaviour live in ui/ once, features build from them. If this fails, use
 * or add a part in ui/ -- don't loosen the test.
 */
import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";
import baseline from "./atomic-baseline.json";

const SRC = join(__dirname, "..");

function files(dir: string, ext: RegExp): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const p = join(dir, e.name);
    if (e.isDirectory()) return e.name === "node_modules" ? [] : files(p, ext);
    return ext.test(e.name) && !/\.test\.tsx?$/.test(e.name) ? [p] : [];
  });
}

const rel = (p: string) => relative(SRC, p).split("\\").join("/");
const outsideUi = (p: string) => !rel(p).startsWith("ui/");
const sources = files(SRC, /\.tsx?$/).filter(outsideUi);
const tsx = sources.filter((p) => p.endsWith(".tsx"));
const css = files(SRC, /\.css$/).filter(outsideUi);
const read = (p: string) => readFileSync(p, "utf8");

/** Raw elements that should come from a part. Per file, only ever fewer. */
const COUNTED: Record<string, RegExp> = {
  button: /<button\b/g,
  input: /<input\b/g,
  select: /<select\b/g,
  svg: /<svg\b/g,
  menu: /role="menu"/g,
  dialog: /role="dialog"/g,
};

/** Old feature button classes whose look is now <Button>'s. On a raw
 * <button> they mean a copy of the button style is back. */
const RETIRED_BUTTON_CLASSES = [
  "settings-save",
  "settings-voice-button",
  "voice-manager-action",
  "voice-picker-manage",
  "settings-library-choose-button",
  "settings-library-clear-button",
  "storage-audio-btn",
  "edit-details-save",
  "edit-details-cancel",
  "dl-ghost",
  "dl-action",
  "modal-close",
];

/** Not dialogs, so they may use the dialog hooks themselves: the docked
 * voice panel, and the hooks' own plumbing. */
const MAY_USE_DIALOG_HOOKS = ["components/EngineVoicePicker.tsx", "player/keyboardShortcuts.ts", "lib/"];

function count(text: string): Record<string, number> {
  const out: Record<string, number> = {};
  for (const [k, re] of Object.entries(COUNTED)) {
    const n = text.match(re)?.length ?? 0;
    if (n) out[k] = n;
  }
  return out;
}

describe("atomic design guard", () => {
  it("dialog markup lives only in ui/ (use <Modal>)", () => {
    const bad = tsx.filter((p) => /className=["{][^"}]*\bmodal(-overlay|-header)?\b(?!-)/.test(read(p))).map(rel);
    expect(bad, "build dialogs with <Modal> from ../ui").toEqual([]);
  });

  it("features don't wire dialog hooks by hand (<Modal> does)", () => {
    const bad = sources
      .filter((p) => !MAY_USE_DIALOG_HOOKS.some((ok) => rel(p).startsWith(ok)))
      .filter((p) => /from "[./]*lib\/(useEscapeToClose|useModalFocus)"/.test(read(p)))
      .map(rel);
    expect(bad, "a dialog is a <Modal>; it handles Escape and focus").toEqual([]);
  });

  it("CSS outside ui/ never styles a part's own .ui- classes", () => {
    const bad = css.filter((p) => /\.ui-[a-z]/.test(read(p))).map(rel);
    expect(bad, "change the part in ui/, or add a variant").toEqual([]);
  });

  it("retired button classes only appear on <Button>", () => {
    const bad: string[] = [];
    for (const p of tsx) {
      for (const m of read(p).matchAll(/<button\b[^>]*?className=(?:"([^"]*)"|\{`([^`]*)`\})/gs)) {
        const names = (m[1] ?? m[2]).split(/\s+/);
        const hit = RETIRED_BUTTON_CLASSES.find((c) => names.includes(c));
        if (hit) bad.push(`${rel(p)}: <button className="${hit}">`);
      }
    }
    expect(bad, "use <Button> (or <CloseButton>) from ../ui").toEqual([]);
  });

  it("raw controls only ever go down (ui/atomic-baseline.json)", () => {
    const allowed = baseline as Record<string, Record<string, number>>;
    const problems: string[] = [];
    for (const p of tsx) {
      const have = count(read(p));
      const may = allowed[rel(p)] ?? {};
      for (const k of new Set([...Object.keys(have), ...Object.keys(may)])) {
        const h = have[k] ?? 0;
        const m = may[k] ?? 0;
        if (h > m) problems.push(`${rel(p)}: ${h} raw ${k} (baseline ${m}) -- use a part from ui/ instead`);
        if (h < m) problems.push(`${rel(p)}: ${k} went down to ${h} (baseline ${m}): run \`npm run ui:baseline\` to lower it`);
      }
    }
    for (const f of Object.keys(allowed)) {
      if (!tsx.some((p) => rel(p) === f)) problems.push(`${f}: gone, remove it from the baseline`);
    }
    expect(problems).toEqual([]);
  });
});
