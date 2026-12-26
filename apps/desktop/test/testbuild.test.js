// scripts/publish-test-build.sh (ADR 51) against a fake `gh`: what it
// publishes, in which order, what it cleans up, and that the app's own
// reader (src/updates.js) finds the tag it makes.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { spawnSync } = require("node:child_process");
const { releaseTag } = require("../src/github");

const REPO = path.join(__dirname, "..", "..", "..");
const SCRIPT = path.join(REPO, "scripts", "publish-test-build.sh");
const git = (...args) => spawnSync("git", args, { cwd: REPO, encoding: "utf8" }).stdout.trim();
const HEAD = git("rev-parse", "HEAD");

// Bash and jq, as on the CI runner; Windows never runs this script.
const skip = process.platform === "win32" || spawnSync("jq", ["--version"]).status !== 0 ? "needs bash and jq" : false;

const FAKE_GH = `#!/usr/bin/env bash
echo "$*" >> "$FAKE/log"
if [ "$1" = api ]; then
  while [ $# -gt 1 ]; do
    case "$1" in repos/*) url=$1 ;; --jq) jq=$2 ;; esac; shift
  done
  [ -n "$jq" ] || jq=$1
  case "$url" in
    */releases/tags/*) jq -r --arg t "\${url##*/}" ".[] | select(.tag_name == \\$t) | $jq" "$FAKE/releases.json" ;;
    *) jq -r "$jq" "$FAKE/releases.json" ;;
  esac
elif [ "$2" = edit ] && [ -n "$REFUSE" ] && [[ "$*" != *"--target main"* ]]; then
  exit 1
elif [ "$2" = create ]; then
  while [ $# -gt 0 ]; do [ "$1" = --notes-file ] && cp "$2" "$FAKE/notes"; shift; done
fi
`;

function setup(releases) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-testbuild-"));
  fs.writeFileSync(path.join(dir, "gh"), FAKE_GH, { mode: 0o755 });
  fs.writeFileSync(path.join(dir, "releases.json"), JSON.stringify(releases));
  const dist = path.join(dir, "dist");
  fs.mkdirSync(dist);
  for (const f of ["release.json", "Kotoba.AppImage"]) fs.writeFileSync(path.join(dist, f), "{}");
  const run = (args, env = {}) => {
    const r = spawnSync("bash", [SCRIPT, ...args], {
      encoding: "utf8",
      env: { ...process.env, GITHUB_REPOSITORY: "o/r", FAKE: dir, PATH: `${dir}:${process.env.PATH}`, ...env },
    });
    const log = fs.existsSync(path.join(dir, "log")) ? fs.readFileSync(path.join(dir, "log"), "utf8").trim().split("\n") : [];
    return { ...r, changes: log.filter((l) => l.startsWith("release ")) };
  };
  return { dir, dist, run };
}
const build = (n, extra = {}) => ({ tag_name: `test-1.1.0-dev.${n}`, draft: false, body: `Notes\n\nBuilt from commit ${HEAD}.`, ...extra });
const others = [{ tag_name: "v1.0.0", draft: false, body: "" }, { tag_name: "v1.1.0", draft: true, body: "" }];

test("a test build goes up as a draft, is published, and old ones are deleted", { skip }, () => {
  const { dir, dist, run } = setup([...others, build(9), build(11), build(10), build(8), build(12, { draft: true })]);
  const r = run([dist, "1.1.0-dev.13"], { KEEP: "2" });
  assert.equal(r.status, 0, r.stderr);
  const [dropped, create, publish, ...pruned] = r.changes;
  assert.match(dropped, /^release delete test-1\.1\.0-dev\.12 /); // a run that stopped halfway
  assert.ok(create.startsWith(`release create ${releaseTag("1.1.0-dev.13")} `));
  assert.match(create, new RegExp(`--draft --prerelease --latest=false --target ${HEAD}`));
  assert.match(create, /release\.json/);
  assert.match(publish, /^release edit test-1\.1\.0-dev\.13 .*--draft=false --prerelease --latest=false$/);
  assert.deepEqual(pruned.map((l) => l.split(" ")[2]), ["test-1.1.0-dev.9", "test-1.1.0-dev.8"]);
  const notes = fs.readFileSync(path.join(dir, "notes"), "utf8");
  assert.match(notes, /less tested than a release/);
  assert.ok(!notes.includes("Since the last test build")); // the same commit
  assert.ok(notes.trimEnd().endsWith(`Built from commit ${HEAD}.`));
});

test("a refused tag goes on main; a published build isn't published twice", { skip }, () => {
  const { dist, run } = setup([]);
  let r = run([dist, "1.1.0-dev.13"], { REFUSE: "1" });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.changes.at(-1), /--target main --draft=false/);
  const again = setup([build(13)]);
  r = again.run([again.dist, "1.1.0-dev.13"]);
  assert.equal(r.status, 0, r.stderr);
  assert.deepEqual(r.changes, []);
});

test("--last names the newest test build's commit; a bad version is refused", { skip }, () => {
  assert.equal(setup([...others, build(9, { body: "no commit" }), build(10)]).run(["--last"]).stdout.trim(), HEAD);
  const none = setup(others).run(["--last"]);
  assert.equal(none.status, 0, none.stderr);
  assert.equal(none.stdout.trim(), "");
  const { dist, run } = setup([]);
  assert.notEqual(run([dist, "1.1.0"]).status, 0);
});
