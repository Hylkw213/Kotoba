// Clears away what a land leaves behind: `scripts/dev-land.sh` runs this
// once a branch is on `dev`.
//
//   node scripts/hub/land-cleanup.mjs BRANCH TIP BASE
//
// TIP is the commit that was landed, BASE where it forked from `dev`. Goes:
// the branch, its worktree, and its preview in the hub with the preview's
// data. The same for branches that were merged into it (their commits are
// in TIP and not in BASE), since they landed with it.
//
// Stays, with the reason printed: a branch that got commits after TIP, a
// worktree with uncommitted or new files, one that a program still runs in
// (the hub itself, a terminal). Those are written down in the git dir and
// tried again at the next land.

import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { nameFor, parseWorktrees, uniqueNames } from "./lib.mjs";

// Written by a type check, in git by accident of history: never work.
const GENERATED = new Set(["apps/web/tsconfig.tsbuildinfo"]);
const KEEP = new Set(["main", "dev"]);

/** Programs with their folder or their script inside `dir`, without this one
 * and those that started it (a land is run from the worktree it lands). */
export function programsIn(dir, proc = "/proc") {
  const read = (f) => { try { return fs.readFileSync(f, "utf8"); } catch { return ""; } };
  const mine = new Set();
  for (let pid = process.pid; pid > 1 && !mine.has(pid);) {
    mine.add(pid);
    pid = Number(/^PPid:\s*(\d+)/m.exec(read(`${proc}/${pid}/status`))?.[1] ?? 0);
  }
  const out = [];
  for (const pid of fs.existsSync(proc) ? fs.readdirSync(proc) : []) {
    if (!/^\d+$/.test(pid) || mine.has(Number(pid))) continue;
    let cwd = "";
    try { cwd = fs.readlinkSync(`${proc}/${pid}/cwd`); } catch { /* not ours to see */ }
    const args = read(`${proc}/${pid}/cmdline`).split("\0");
    if (cwd === dir || cwd.startsWith(`${dir}/`) || args.some((a) => a.startsWith(`${dir}/`))) out.push(`${path.basename(args[0] || "?")} (${pid})`);
  }
  return out;
}

/** `stopPreview(name)` stops it in the hub, if that runs. */
export async function cleanUp({ repo, branch, tip, base, state, stopPreview, programs = programsIn, log = console.log }) {
  const git = (...args) => execFileSync("git", ["-C", repo, ...args], { encoding: "utf8", stdio: ["ignore", "pipe", "pipe"] }).trimEnd();
  const isIn = (a, b) => { try { git("merge-base", "--is-ancestor", a, b); return true; } catch { return false; } };
  const tipOf = (b) => { try { return git("rev-parse", "-q", "--verify", `refs/heads/${b}`); } catch { return null; } };

  const pendingFile = path.join(path.resolve(repo, git("rev-parse", "--git-common-dir")), "land-cleanup.json");
  let landed = {};
  try { landed = JSON.parse(fs.readFileSync(pendingFile, "utf8")); } catch { /* none waiting */ }
  if (branch) {
    landed[branch] = tip;
    for (const line of git("for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads").split("\n")) {
      const [b, at] = line.split(" ");
      if (at !== tip && isIn(at, tip) && !isIn(at, base)) landed[b] ??= at;
    }
  }

  const list = parseWorktrees(git("worktree", "list", "--porcelain"));
  const names = uniqueNames(list.map((w) => nameFor(w.path, list[0].path, path.join(state, "checkouts", "main"))));
  const waiting = {};
  for (const [b, at] of Object.entries(landed)) {
    if (KEEP.has(b) || !tipOf(b)) continue;
    if (tipOf(b) !== at) { log(`kept ${b}: it has commits that didn't land`); continue; }
    const i = list.findIndex((w) => w.branch === b);
    const keep = (why) => { waiting[b] = at; log(`kept ${b}: ${why}. The next land tries again.`); };
    try {
      if (i === 0) { keep("it is checked out in the main folder"); continue; }
      if (i > 0) {
        const dir = list[i].path;
        const changed = execFileSync("git", ["-C", dir, "status", "--porcelain", "-z", "--no-renames"], { encoding: "utf8" })
          .split("\0").filter(Boolean).map((l) => l.slice(3)).filter((f) => !GENERATED.has(f));
        if (changed.length) { keep(`${dir} has work that isn't committed (${changed.slice(0, 3).join(", ")})`); continue; }
        // Its own preview runs in it too, so that goes first. Not when the hub does.
        const hub = programs(path.join(dir, "scripts/hub"));
        if (hub.length) { keep(`the hub runs from ${dir}`); continue; }
        await stopPreview(names[i]);
        const busy = programs(dir);
        if (busy.length) { keep(`${busy.slice(0, 3).join(", ")} still runs in ${dir}`); continue; }
        git("worktree", "remove", "--force", dir);
        fs.rmSync(path.join(state, names[i]), { recursive: true, force: true });
      }
      git("branch", "-q", "-D", b);
      log(`cleaned up ${b}${i > 0 ? `: ${list[i].path} and its preview` : ""} (to get it back: git branch ${b} ${at.slice(0, 9)})`);
    } catch (e) {
      keep(String(e.stderr || e.message).trim());
    }
  }
  if (Object.keys(waiting).length) fs.writeFileSync(pendingFile, JSON.stringify(waiting, null, 2));
  else fs.rmSync(pendingFile, { force: true });
}

if (process.argv[1] && fs.realpathSync(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const [branch, tip, base] = process.argv.slice(2);
  const hub = `http://127.0.0.1:${process.env.KOTOBA_HUB_PORT || 7000}`;
  await cleanUp({
    repo: process.cwd(), branch, tip, base,
    state: path.join(process.env.XDG_STATE_HOME || path.join(os.homedir(), ".local/state"), "kotoba-hub"),
    stopPreview: async (name) => {
      let r;
      try { r = await fetch(`${hub}/api/worktrees/${name}/stop`, { method: "POST" }); } catch { return; } // no hub, no previews
      if (!r.ok && r.status !== 404) throw new Error(`the hub couldn't stop ${name}`);
    },
  });
}
