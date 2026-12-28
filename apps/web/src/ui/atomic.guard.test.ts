/**
 * Keeps the web app atomic (docs/ui-atomic-design.md): shared looks and
 * behaviour live in ui/ once, features build from them. If this fails, use
 * or add a part in ui/ -- don't loosen the test.
 */
import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";
import { PHONE_FILE, phoneTokens } from "../../scripts/ui-tokens.mjs";
import baseline from "./atomic-baseline.json";

const SRC = join(__dirname, "..");

function files(dir: string, ext: RegExp): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) => {
    const p = join(dir, e.name);
    if (e.isDirectory()) return e.name === "node_modules" ? [] : files(p, ext);
    return ext.test(e.name) && !/\.test\.tsx?$/.test(e.name) ? [p] : [];
  });
}

function testFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((e) =>
    e.isDirectory() ? testFiles(join(dir, e.name)) : /\.test\.tsx$/.test(e.name) ? [join(dir, e.name)] : [],
  );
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
  alertdialog: /role="alertdialog"/g,
};

/** Old feature button classes whose look is now <Button>'s or
 * <IconButton>'s. On a raw <button> they mean a copy of the style is back. */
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
  // Icon buttons: <IconButton>.
  "player-bar-icon",
  "reader-icon-button",
  "nav-hide-button",
  "generation-queue-btn",
  "dl-menu-button",
  "dl-cog",
  "np-btn",
  "exports-icon-btn",
  "library-item-menu-button",
  "book-search-close",
  "voice-row-icon",
  "voice-row-preview",
  "status-banner-dismiss",
  // Nav rows, play buttons, clickable titles: <NavItem>, <IconButton
  // variant="play">, <TextButton>.
  "nav-item",
  "settings-nav-item",
  "player-bar-toggle",
  "np-toggle",
  "dl-hero-pause",
  "disk-delete",
  "np-title",
  "disk-title",
  "dl-title",
  "dl-hero-title",
  "stats-book-title",
  "disk-unused",
  "player-bar-making",
  // Rows, cover ticks, bar text buttons: <RowButton>, <CoverCheck>,
  // <Button variant="quiet"|"inverse"|"play">.
  "book-search-hit",
  "collections-pick",
  "bookmark-row-main",
  "voice-row-select",
  "generation-now",
  "generation-queue-open",
  "toast-action",
  "recenter-btn",
  "setup-pill",
  "now-playing-here",
  "bookmark-marker",
  "continue-row-arrow",
  "player-bar-voice",
  // Chips and segmented controls: <Chip>, <SegmentedControl>.
  "collection-chip-count",
  "voice-picker-chip-count",
  "listen-mode-tab",
  "stats-period-option",
  "segmented-option",
  "player-bar-speed-chip",
  // More text buttons: <Button variant size pill>.
  "selection-primary",
  "selection-secondary",
  "export-start",
  "export-cancel",
  "exports-item-confirm-yes",
  "exports-item-confirm-no",
  "exports-item-retry",
  "trash-item-restore",
  "library-tab-open-settings",
  "reader-open-error-primary",
  "reader-open-error-secondary",
  "bookmark-cancel",
  "bookmark-delete",
  "bookmarks-export",
  "setup-hide",
  "prepare-listen",
  "reading-settings-reset",
  "progress-bar-cancel",
  "player-bar-retry",
  "export-existing-override",
  "dl-link",
  "downloads-confirm-yes",
  "downloads-confirm-no",
  "downloads-delete",
  "disk-confirm-delete",
  "disk-confirm-cancel",
];

/** Not dialogs, so they may use the dialog hooks themselves: the docked
 * voice panel, and the hooks' own plumbing. */
const MAY_USE_DIALOG_HOOKS = ["components/EngineVoicePicker.tsx", "player/keyboardShortcuts.ts", "lib/"];

/** A gap written out by hand. Past the scale's end (40px) it is a layout
 * dimension (the reading column's edges), and 0 and 1px are fine too. */
const spacing = (value: string) =>
  [...value.matchAll(/(?<![\w.])-?([\d.]+)(px|rem)\b/g)].some((m) => {
    const px = Number(m[1]) * (m[2] === "rem" ? 16 : 1);
    return px > 1 && px <= 40;
  });

/** Why a declaration should use a token, or null when it's fine. */
function offScale(prop: string, value: string): string | null {
  const plain = value.replace(/url\([^)]*\)/g, "").replace(/(var|calc|env|min|max|clamp)\((?:[^()]|\([^()]*\))*\)/g, "");
  if (/#[0-9a-f]{3,8}\b|\b(rgba?|hsla?)\(/i.test(value.replace(/url\([^)]*\)/g, ""))) return "a colour token";
  const size = /(?<![\w.])-?(?!1px)[\d.]*[1-9][\d.]*(px|rem)\b/;
  if (prop === "font-size" && size.test(plain)) return "--font-size-*";
  if (prop === "font-weight" && /^\d/.test(value)) return "--weight-*";
  if (/^border(-[a-z]+)*-radius$/.test(prop) && size.test(plain)) return "--radius-*";
  if (/^(gap|row-gap|column-gap|(padding|margin)(-[a-z]+)*)$/.test(prop) && spacing(plain)) return "--space-*";
  if (prop === "z-index" && Number(value) > 5) return "--z-*";
  return null;
}

/** How a part looks: never set from a feature. Where it sits and how much
 * room it takes (margin, padding, width, height, opacity to hide it) may be. */
const LOOK =
  /^(color|background(-(color|image))?|border(-(top|right|bottom|left))?(-(color|width|style|radius))?|border-.*-radius|box-shadow|font(-(family|size|weight|style))?|letter-spacing|line-height|text-(transform|shadow|decoration.*))$/;
/** Classes that say what state something is in, on parts and on plain
 * elements alike. */
const STATES = new Set(["active", "selected", "current", "danger", "disabled", "is-visible"]);

/** Every class a feature puts on a part: `<Button className="...">`. */
function classesOnParts(parts: string[]): Map<string, string> {
  const out = new Map<string, string>();
  const tag = new RegExp(`<(${parts.join("|")})\\b((?:[^<>{}]|=>|\\{(?:[^{}]|\\{[^{}]*\\})*\\})*?)\\sclassName=(?:"([^"]+)"|\\{((?:[^{}]|\\{[^{}]*\\})*)\\})`, "g");
  for (const p of tsx) {
    for (const m of read(p).matchAll(tag)) {
      const names = m[3] ?? [...m[4].matchAll(/["`]([^"`$]+)/g)].map((q) => q[1]).join(" ");
      for (const c of names.split(/\s+/)) if (/^[a-z][\w-]*[a-z0-9]$/.test(c) && !STATES.has(c)) out.set(c, m[1]);
    }
  }
  return out;
}

const partNames = [...read(join(SRC, "ui/index.ts")).matchAll(/export \{([^}]*)\}/g)]
  .flatMap((m) => m[1].split(","))
  .map((n) => n.trim())
  .filter((n) => /^[A-Z]/.test(n));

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
      .filter((p) => /import[^;]*\b(useEscapeToClose|useModalFocus)\b/.test(read(p)))
      .map(rel);
    expect(bad, "a dialog is a <Modal>; it handles Escape and focus").toEqual([]);
  });

  it("CSS outside ui/ never styles a part's own .ui- classes", () => {
    // `:not(.ui-button, …)` is allowed: it keeps a rule for raw elements off
    // the parts (see "How the web CSS is layered" in the guide).
    const bad = css
      .filter((p) => /\.ui-[a-z]/.test(read(p).replace(/:not\([^)]*\)/g, "")))
      .map(rel);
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
    expect(bad, "use <Button>, <IconButton> or <CloseButton> from ../ui").toEqual([]);
  });

  it("help and error text are <Hint> and <ErrorText>", () => {
    const bad: string[] = [];
    for (const p of tsx) {
      for (const m of read(p).matchAll(/<([a-z][a-z0-9]*)\b[^>]*?className="([^"]*)"/gs)) {
        const names = m[2].split(/\s+/);
        const hit = ["settings-desc", "settings-error"].find((c) => names.includes(c));
        if (hit) bad.push(`${rel(p)}: <${m[1]} className="${hit}">`);
      }
    }
    expect(bad, "use <Hint> or <ErrorText> from ../ui").toEqual([]);
  });

  it("an error message is an <ErrorText>, not red text", () => {
    const bad = css.flatMap((p) =>
      [...read(p).matchAll(/([^{}]*(?:error|message)[^{}]*)\{[^{}]*[\s;{]color:\s*var\(--danger\)/g)]
        .map((m) => `${rel(p)}: ${m[1].trim().split("\n").pop()}`),
    );
    expect(bad, "use <ErrorText> from ../ui").toEqual([]);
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

  it("CSS takes its values from the tokens (ui/tokens.css)", () => {
    const bad: string[] = [];
    for (const p of files(SRC, /\.css$/).filter((f) => rel(f) !== "ui/tokens.css")) {
      const text = read(p).replace(/\/\*[\s\S]*?\*\//g, (c) => c.replace(/[^\n]/g, " "));
      for (const m of text.matchAll(/(?<=[{;\s])(-{0,2}[a-z][\w-]*)\s*:\s*([^;{}]+)(?=[;}])/g)) {
        const [prop, value] = [m[1], m[2].replace(/\s+/g, " ").trim()];
        const why = offScale(prop, value);
        if (!why) continue;
        bad.push(`${rel(p)}:${text.slice(0, m.index).split("\n").length} ${prop}: ${value} -- ${why}`);
      }
    }
    expect(bad, "see docs/design-system.md").toEqual([]);
  });

  it("components don't write colours", () => {
    const bad = tsx.filter((p) => /["'`]#[0-9a-f]{3,8}["'`]|["'`]rgba?\(/i.test(read(p))).map(rel);
    expect(bad, "use a token: a class, or var(--…)").toEqual([]);
  });

  it("every token that is used exists", () => {
    const all = files(SRC, /\.(css|tsx?)$/).map(read).join("\n");
    const defined = new Set([...all.matchAll(/(--[a-z][\w-]*)"?\]?\s*:|setProperty\(\s*"(--[\w-]+)"/g)].map((m) => m[1] ?? m[2]));
    const missing = [...new Set([...all.matchAll(/var\((--[a-z][\w-]*)\)/g)].map((m) => m[1]))].filter((n) => !defined.has(n));
    expect(missing).toEqual([]);
  });

  it("the phone's tokens are up to date (npm run ui:tokens)", () => {
    expect(readFileSync(PHONE_FILE, "utf8")).toBe(phoneTokens());
  });

  it("the gallery shows every part", () => {
    const gallery = read(join(SRC, "gallery/Gallery.tsx"));
    expect(partNames.filter((n) => !new RegExp(`<${n}\\b`).test(gallery)), "add it to src/gallery/Gallery.tsx").toEqual([]);
  });

  it("a feature's CSS on a part is layout, not its look", () => {
    // <Surface> has no look but its tokens: the background is the feature's.
    const on = classesOnParts(partNames.filter((n) => n !== "Surface"));
    expect(on.size).toBeGreaterThan(100); // the search itself still works
    const bad: string[] = [];
    for (const p of css.filter((f) => !rel(f).startsWith("gallery/"))) {
      const text = read(p).replace(/\/\*[\s\S]*?\*\//g, (c) => c.replace(/[^\n]/g, " "));
      for (const m of text.matchAll(/([^{};]+)\{([^{}]*)\}/g)) {
        const look = m[2].split(";").map((d) => d.split(":")[0].trim()).filter((d) => LOOK.test(d));
        if (look.length === 0) continue;
        for (const sel of m[1].split(/,(?![^(]*\))/)) {
          // Only what the rule is about: the last element, and not ::before.
          const last = sel.replace(/:(not|has)\([^)]*\)/g, "").trim().split(/[\s>+~]+/).pop() ?? "";
          if (last.includes("::")) continue;
          const hit = [...last.matchAll(/\.([\w-]+)/g)].map((c) => c[1]).find((c) => on.has(c));
          if (hit) bad.push(`${rel(p)}: ${sel.trim()} sets ${look.join(", ")} on a <${on.get(hit)}>`);
        }
      }
    }
    expect(bad, "add a variant to the part, or style the element around it").toEqual([]);
  });

  it("parts are built from parts: ui/ imports nothing from outside it", () => {
    const bad = files(join(SRC, "ui"), /\.tsx?$/).flatMap((p) =>
      [...read(p).matchAll(/from "((?:\.\.\/)+[^"]*)"/g)]
        .filter((m) => rel(join(p, "..", m[1])).split("/")[0] !== "ui")
        .map((m) => `${rel(p)}: ${m[1]}`),
    );
    expect(bad, "take it as a prop, or move it into ui/").toEqual([]);
  });

  it("every part has a test in ui/", () => {
    const tests = testFiles(join(SRC, "ui")).map(read).join("\n");
    expect(partNames.filter((n) => !new RegExp(`<${n}\\b`).test(tests))).toEqual([]);
  });
});
