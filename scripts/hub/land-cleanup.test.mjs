// node --test scripts/hub/
import test from "node:test";
import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { cleanUp } from "./land-cleanup.mjs";

function setup(t) {
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "land-cleanup-")));
  t.after(() => fs.rmSync(root, { recursive: true, force: true }));
  const repo = path.join(root, "Kotoba"), state = path.join(root, "state");
  const git = (dir, ...a) => execFileSync("git", ["-C", dir, "-c", "user.name=t", "-c", "user.email=t@example.com", ...a], { encoding: "utf8" }).trim();
  fs.mkdirSync(repo);
  git(repo, "init", "-q", "-b", "main");
  const commit = (dir, file) => { fs.writeFileSync(path.join(dir, file), file); git(dir, "add", file); git(dir, "commit", "-q", "-m", file); return git(dir, "rev-parse", "HEAD"); };
  const base = commit(repo, "a");
  git(repo, "branch", "dev");
  const add = (name, from = "dev") => {
    const dir = path.join(root, `Kotoba-${name}`);
    git(repo, "worktree", "add", "-q", "-b", name, dir, from);
    fs.mkdirSync(path.join(state, name, "data"), { recursive: true });
    return dir;
  };
  const stopped = [], said = [];
  const run = (o) => cleanUp({ repo, base, state, stopPreview: async (n) => { stopped.push(n); }, programs: () => [], log: (l) => said.push(l), ...o });
  const there = (name) => [fs.existsSync(path.join(root, `Kotoba-${name}`)), fs.existsSync(path.join(state, name)), git(repo, "branch", "--list", name) !== ""];
  return { git, commit, add, run, there, stopped, said };
}
const GONE = [false, false, false], KEPT = [true, true, true];

test("the landed branch goes, and one merged into it; others stay", async (t) => {
  const s = setup(t);
  const menu = s.add("menu"); s.commit(menu, "m");
  const fix = s.add("fix"); s.commit(fix, "f"); s.git(fix, "merge", "-q", "--no-edit", "menu");
  const other = s.add("other"); s.commit(other, "o");
  s.add("fresh"); // nothing of its own yet
  await s.run({ branch: "fix", tip: s.git(fix, "rev-parse", "HEAD") });
  assert.deepEqual([s.there("fix"), s.there("menu"), s.there("other"), s.there("fresh")], [GONE, GONE, KEPT, KEPT]);
  assert.deepEqual(s.stopped.sort(), ["fix", "menu"]);
});

test("unsaved work and commits made during the land are never removed", async (t) => {
  const s = setup(t);
  const a = s.add("a1"), tip = s.commit(a, "x");
  fs.writeFileSync(path.join(a, "new-file"), "work");
  await s.run({ branch: "a1", tip });
  assert.deepEqual(s.there("a1"), KEPT);
  assert.deepEqual(s.stopped, []);
  s.commit(a, "new-file");
  await s.run({ branch: "a1", tip });
  assert.deepEqual(s.there("a1"), KEPT);
  assert.match(s.said.join("\n"), /new-file[^]*commits that didn't land/);
});

test("what was in use is cleaned up at the next land", async (t) => {
  const s = setup(t);
  const a = s.add("a1"), tip = s.commit(a, "x");
  await s.run({ branch: "a1", tip, programs: (dir) => (dir.endsWith("scripts/hub") ? ["node (1)"] : []) });
  assert.deepEqual([s.there("a1"), s.stopped], [KEPT, []]);
  const b = s.add("b1");
  await s.run({ branch: "b1", tip: s.commit(b, "y") });
  assert.deepEqual([s.there("a1"), s.there("b1")], [GONE, GONE]);
});
