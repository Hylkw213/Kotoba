// Pure helpers for the worktree hub (scripts/hub/hub.mjs), kept apart so
// they can be tested without starting anything (lib.test.mjs).

import path from "node:path";

/** `git worktree list --porcelain` -> [{ path, head, branch|null, detached }].
 * Bare and prunable entries are left out. */
export function parseWorktrees(porcelain) {
  const out = [];
  for (const block of porcelain.split(/\n\n+/)) {
    const lines = block.split("\n").filter(Boolean);
    if (!lines.length) continue;
    const wt = { path: null, head: null, branch: null, detached: false };
    let skip = false;
    for (const line of lines) {
      const [key, ...rest] = line.split(" ");
      const value = rest.join(" ");
      if (key === "worktree") wt.path = value;
      else if (key === "HEAD") wt.head = value;
      else if (key === "branch") wt.branch = value.replace(/^refs\/heads\//, "");
      else if (key === "detached") wt.detached = true;
      else if (key === "bare" || key === "prunable") skip = true;
    }
    if (wt.path && !skip) out.push(wt);
  }
  return out;
}

/** The subdomain for a worktree: lower case, the `kotoba-` prefix dropped,
 * only [a-z0-9-]. "main" is the hub's own checkout of origin/main
 * (`latestPath`); the repo's main checkout, which can be behind, is
 * "main-checkout". A checkout in a folder called `src` takes its parent's
 * name (kotoba-chaos-3/src -> chaos-3). */
export function nameFor(wtPath, mainPath, latestPath = null) {
  if (latestPath && path.resolve(wtPath) === path.resolve(latestPath)) return "main";
  if (path.resolve(wtPath) === path.resolve(mainPath)) return "main-checkout";
  let base = path.basename(wtPath);
  if (base === "src") base = path.basename(path.dirname(wtPath));
  const name = base
    .toLowerCase()
    .replace(/^kotoba-?/, "")
    .replace(/[^a-z0-9-]+/g, "-")
    .replace(/^-+|-+$/g, "");
  return name || "wt";
}

/** Gives every name a unique one (a second "foo" becomes "foo-2"), in order. */
export function uniqueNames(names) {
  const seen = new Map();
  return names.map((n) => {
    const count = (seen.get(n) || 0) + 1;
    seen.set(n, count);
    return count === 1 ? n : `${n}-${count}`;
  });
}

/** Ports for each name, kept stable between runs: `known` ({ name: slot })
 * is what an earlier run gave out. A new name gets the lowest free slot.
 * Slot i is Vite on base + 2i and the api on base + 2i + 1 (portsFor). Returns the
 * updated map (a new object). */
export function assignSlots(names, known = {}) {
  const slots = { ...known };
  const used = new Set(Object.values(slots));
  for (const n of names) {
    if (slots[n] !== undefined) continue;
    let i = 0;
    while (used.has(i)) i++;
    slots[n] = i;
    used.add(i);
  }
  return slots;
}

export function portsFor(slot, base) {
  return { vite: base + 2 * slot, api: base + 2 * slot + 1, engine: base + 1000 + slot, firstStart: base + 2000 + slot };
}

/** Which page a request's Host header asks for: { kind: "hub" } for
 * localhost / 127.0.0.1, { kind: "worktree", name } for <name>.localhost
 * (with firstStart: true for first-start.<name>.localhost, first-start.mjs),
 * or null for anything else (refused: DNS rebinding). Port must match. */
export function routeHost(host, port) {
  if (!host) return null;
  const m = /^([a-z0-9.-]+|\[::1\])(?::(\d+))?$/i.exec(host);
  if (!m) return null;
  if (Number(m[2] || 80) !== port) return null;
  const h = m[1].toLowerCase();
  if (h === "localhost" || h === "127.0.0.1" || h === "[::1]") return { kind: "hub" };
  const sub = /^(first-start\.)?([a-z0-9-]+)\.localhost$/.exec(h);
  if (!sub) return null;
  return { kind: "worktree", name: sub[2], ...(sub[1] ? { firstStart: true } : {}) };
}

/** Whether an Origin header may make changes on the hub: the hub page itself
 * or a worktree page served by it. A missing Origin (curl) is allowed. */
export function originAllowed(origin, port) {
  if (!origin) return true;
  try {
    const u = new URL(origin);
    return u.protocol === "http:" && routeHost(u.host, port) !== null;
  } catch {
    return false;
  }
}

/** The issue number a branch name ends with (player-bar-regroup-293 -> 293). */
export function issueFromBranch(branch) {
  const m = /(?:^|[-_/])(\d{2,5})$/.exec(branch || "");
  return m ? Number(m[1]) : null;
}

/** From a transcript's tail: the last `cwd` and the last ai-title in it. */
export function sessionInfo(text) {
  let cwd = null;
  let title = null;
  for (const m of text.matchAll(/"cwd":"((?:[^"\\]|\\.)*)"/g)) cwd = m[1];
  for (const m of text.matchAll(/"aiTitle":"((?:[^"\\]|\\.)*)"/g)) title = m[1];
  const unescape = (s) => (s == null ? s : JSON.parse(`"${s}"`));
  return { cwd: unescape(cwd), title: unescape(title) };
}

/** The worktree a path is in: the longest worktree path that contains it. */
export function worktreeForPath(p, wtPaths) {
  let best = null;
  for (const w of wtPaths) {
    if ((p === w || p.startsWith(w + "/")) && (!best || w.length > best.length)) best = w;
  }
  return best;
}

/** Checks and tidies a brief an agent sends (`hub up`): a title and a
 * summary of what changed (steps to try are optional and not shown). Throws with a message for the
 * agent when something is missing. */
export function normalizeBrief(input) {
  const str = (v, max) => String(v ?? "").trim().slice(0, max);
  const title = str(input?.title, 120);
  const summary = str(input?.summary, 2000);
  const test = (Array.isArray(input?.test) ? input.test : [input?.test])
    .map((t) => str(t, 400))
    .filter(Boolean)
    .slice(0, 20);
  const missing = [!title && "--title", !summary && "--summary"].filter(Boolean);
  if (missing.length) throw new Error(`a brief needs ${missing.join(", ")}`);
  const issue = Number.isInteger(Number(input?.issue)) && Number(input.issue) > 0 ? Number(input.issue) : null;
  return { title, summary, test, issue };
}

/** Where a worktree stands for testing:
 *   "ready"   a brief the maintainer hasn't given a verdict on since it changed
 *   "good" / "needs-work"   their verdict on the current brief
 *   "none"    no brief */
export function testState(brief) {
  if (!brief) return "none";
  const fb = brief.feedback;
  if (!fb || fb.at < brief.updatedAt) return "ready";
  return fb.verdict === "good" ? "good" : "needs-work";
}

const MIN = 60_000;
export const WORKING_MS = 15 * MIN;

/** Whether a worktree is one of the two the maintainer uses most: latest
 * main, and the local `dev` integration branch (CLAUDE.md "Getting changes
 * into main"). They're shown above the list, always. */
export const isPinned = (w) => w.name === "main" || w.branch === "dev";

/** The issue numbers a commit subject names as "(#N)". */
export function issuesIn(subject) {
  return [...String(subject || "").matchAll(/\(#(\d+)\)/g)].map((m) => Number(m[1]));
}

/** A subject without its trailing "(#N)" parts, to match a branch's commit
 * with the one a land or a squash merge made from it. */
export const bareSubject = (s) => String(s || "").replace(/(\s*\(#\d+\))+\s*$/, "").trim();

/** Where a worktree's own work is:
 *   "uncommitted"  files changed and not committed (whatever else)
 *   "landed"       its commits are on dev or main already (w.landed says which)
 *   "unlanded"     commits of its own that are on neither
 *   "none"         nothing of its own */
export function workState(w) {
  if (w.dirty > 0) return "uncommitted";
  if (w.landed) return "landed";
  if (w.ahead > 0) return w.pr?.state === "MERGED" ? "landed" : "unlanded";
  return "none";
}

/** Which group a worktree is in on the hub page, from the maintainer's
 * side, in this order:
 *   "pinned"   dev and latest main (shown above the list)
 *   "done"     everything it did is on dev or main: it can go (wins over
 *              a brief and an active agent)
 *   "you"      a brief to test
 *   "agent"    you said needs work
 *   "working"  its agent is active now
 *   "good"     you said looks good, not landed yet
 *   "open"     work that isn't landed, nobody on it right now
 *   "empty"    nothing of its own */
export function whoseMove(w, now = Date.now()) {
  if (isPinned(w)) return "pinned";
  const work = workState(w);
  // Landed wins over everything: once it's on dev (or main) the worktree
  // leaves the list at once, even with a brief or its agent still active.
  if (work === "landed") return "done";
  const active = w.session ? now - w.session.modified : Infinity;
  if (w.testState === "ready") return "you";
  if (w.testState === "needs-work") return "agent";
  if (active < WORKING_MS) return "working";
  if (w.testState === "good") return "good";
  if (work === "unlanded" || work === "uncommitted") return "open";
  return "empty";
}

/** The voice models the hub can run besides Kokoro (ADR 0038), with their
 * engine modules: the desktop app's list on Linux (apps/desktop/src/
 * enginelist.js; lib.test.mjs checks that they are the same). The api decides from KOTOBA_DEVICE which of them this
 * computer can run (VoxCPM2 needs a GPU). */
export const VOICE_MODELS = {
  kitten: "engine_kitten.engine",
  zonos: "engine_zonos.engine",
  voxcpm: "engine_voxcpm.engine",
};

/** Each voice model's engine port: the ports just below Kokoro's. */
export function modelPorts(enginePort) {
  return Object.fromEntries(Object.keys(VOICE_MODELS).map((id, i, all) => [id, enginePort - all.length + i]));
}

/** The voice models some running api wants an engine for, from each one's
 * `GET /api/engines/processes` body (null when it didn't answer). */
export function wantedModels(bodies) {
  const out = new Set();
  for (const b of bodies) {
    if (!b || !Array.isArray(b.engines)) continue;
    for (const id of b.engines) if (Object.hasOwn(VOICE_MODELS, id)) out.add(id);
  }
  return out;
}

// The books every worktree got before `seeded` listed them.
const FIRST_TEST_BOOKS = [
  "Dr Jekyll and Mr Hyde.pdf",
  "Conversational Health Agent (two-column paper).pdf",
  "Scanned page (OCR).pdf",
  "The Annex Diaries (with pictures).epub",
  "The Annex Diaries (plain front matter).epub",
];

/** What `seeded` says: the test books a worktree was given, or null when
 * it has a library of its own (copied, or there before). */
export function seededBooks(text) {
  const [first, ...books] = text.split("\n").filter(Boolean);
  if (!first?.startsWith("library ")) return null;
  return books.length ? books : FIRST_TEST_BOOKS;
}

export const seededText = (lib, books) => [`library ${lib}`, ...books, ""].join("\n");

/** The packages a pip requirements file names, without their versions. */
export const packageNames = (text) => [...text.matchAll(/^([\w.-]+)(?:\[[^\]]*\])?==/gm)].map((m) => m[1].toLowerCase()).sort();
