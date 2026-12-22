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
 * only [a-z0-9-]. The main checkout is "main". A checkout in a folder
 * called `src` takes its parent's name (kotoba-chaos-3/src -> chaos-3). */
export function nameFor(wtPath, mainPath) {
  if (path.resolve(wtPath) === path.resolve(mainPath)) return "main";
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
 * Slot i is Vite on base + 2i and the api on base + 2i + 1. Returns the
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
  return { vite: base + 2 * slot, api: base + 2 * slot + 1 };
}

/** Which page a request's Host header asks for: { kind: "hub" } for
 * localhost / 127.0.0.1, { kind: "worktree", name } for <name>.localhost,
 * or null for anything else (refused: DNS rebinding). Port must match. */
export function routeHost(host, port) {
  if (!host) return null;
  const m = /^([a-z0-9.-]+|\[::1\])(?::(\d+))?$/i.exec(host);
  if (!m) return null;
  if (Number(m[2] || 80) !== port) return null;
  const h = m[1].toLowerCase();
  if (h === "localhost" || h === "127.0.0.1" || h === "[::1]") return { kind: "hub" };
  const sub = /^([a-z0-9-]+)\.localhost$/.exec(h);
  return sub ? { kind: "worktree", name: sub[1] } : null;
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
