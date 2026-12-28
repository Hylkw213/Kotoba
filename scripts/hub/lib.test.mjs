// node --test scripts/hub/
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import {
  parseWorktrees, nameFor, uniqueNames, assignSlots, portsFor, routeHost,
  originAllowed, issueFromBranch, sessionInfo, worktreeForPath,
} from "./lib.mjs";

test("parseWorktrees reads branches and detached heads, skips prunable", () => {
  const out = parseWorktrees([
    "worktree /w/Kotoba\nHEAD aaa\nbranch refs/heads/main\n",
    "worktree /w/Kotoba-x\nHEAD bbb\ndetached\n",
    "worktree /w/gone\nHEAD ccc\nbranch refs/heads/old\nprunable gitdir file points to non-existent location\n",
  ].join("\n"));
  assert.deepEqual(out, [
    { path: "/w/Kotoba", head: "aaa", branch: "main", detached: false },
    { path: "/w/Kotoba-x", head: "bbb", branch: null, detached: true },
  ]);
});

test("nameFor", () => {
  assert.equal(nameFor("/w/Kotoba", "/w/Kotoba"), "main-checkout");
  assert.equal(nameFor("/s/checkouts/main", "/w/Kotoba", "/s/checkouts/main"), "main");
  assert.equal(nameFor("/w/Kotoba-player-bar-regroup", "/w/Kotoba"), "player-bar-regroup");
  assert.equal(nameFor("/w/kotoba-chaos-3/src", "/w/Kotoba"), "chaos-3");
  assert.equal(nameFor("/w/My_Thing", "/w/Kotoba"), "my-thing");
});

test("uniqueNames", () => {
  assert.deepEqual(uniqueNames(["a", "b", "a"]), ["a", "b", "a-2"]);
});

test("assignSlots keeps known slots and fills gaps", () => {
  assert.deepEqual(assignSlots(["a", "b", "c"], { b: 0, gone: 2 }), { b: 0, gone: 2, a: 1, c: 3 });
  assert.deepEqual(portsFor(3, 7100), { vite: 7106, api: 7107, engine: 8103, firstStart: 9103 });
});

test("routeHost", () => {
  assert.deepEqual(routeHost("localhost:7000", 7000), { kind: "hub" });
  assert.deepEqual(routeHost("127.0.0.1:7000", 7000), { kind: "hub" });
  assert.deepEqual(routeHost("Main.localhost:7000", 7000), { kind: "worktree", name: "main" });
  assert.equal(routeHost("main.localhost:7001", 7000), null);
  assert.equal(routeHost("evil.example:7000", 7000), null);
  assert.equal(routeHost("a.b.localhost:7000", 7000), null);
  assert.deepEqual(routeHost("first-start.dev.localhost:7000", 7000), { kind: "worktree", name: "dev", firstStart: true });
  assert.deepEqual(routeHost("first-start.localhost:7000", 7000), { kind: "worktree", name: "first-start" });
  assert.equal(routeHost(undefined, 7000), null);
});

test("originAllowed", () => {
  assert.ok(originAllowed(undefined, 7000));
  assert.ok(originAllowed("http://localhost:7000", 7000));
  assert.ok(originAllowed("http://main.localhost:7000", 7000));
  assert.ok(!originAllowed("http://evil.example", 7000));
  assert.ok(!originAllowed("null", 7000));
});

test("issueFromBranch", () => {
  assert.equal(issueFromBranch("phone-player-controls-293"), 293);
  assert.equal(issueFromBranch("main"), null);
  assert.equal(issueFromBranch(null), null);
});

test("sessionInfo takes the last cwd and title", () => {
  const text = '{"cwd":"/w/a"}\n{"type":"ai-title","aiTitle":"First"}\n{"cwd":"/w/b"}\n{"aiTitle":"Say \\"hi\\""}';
  assert.deepEqual(sessionInfo(text), { cwd: "/w/b", title: 'Say "hi"' });
});

test("worktreeForPath picks the deepest match", () => {
  const wts = ["/w/Kotoba", "/w/Kotoba/.claude/worktrees/x"];
  assert.equal(worktreeForPath("/w/Kotoba/apps", wts), "/w/Kotoba");
  assert.equal(worktreeForPath("/w/Kotoba/.claude/worktrees/x/apps", wts), "/w/Kotoba/.claude/worktrees/x");
  assert.equal(worktreeForPath("/w/Kotoba-hub", wts), null);
});

import { normalizeBrief, testState } from "./lib.mjs";

test("normalizeBrief needs a title and a summary", () => {
  assert.throws(() => normalizeBrief({ title: "x" }), /--summary$/);
  assert.deepEqual(normalizeBrief({ title: "T", summary: "S" }).test, []);
  assert.deepEqual(normalizeBrief({ title: " T ", summary: "S", test: ["a", "", "b"], issue: "12" }),
    { title: "T", summary: "S", test: ["a", "b"], issue: 12 });
  assert.deepEqual(normalizeBrief({ title: "T", summary: "S", test: "one" }).test, ["one"]);
});

test("testState", () => {
  assert.equal(testState(null), "none");
  assert.equal(testState({ updatedAt: 5 }), "ready");
  assert.equal(testState({ updatedAt: 5, feedback: { verdict: "good", at: 6 } }), "good");
  assert.equal(testState({ updatedAt: 7, feedback: { verdict: "good", at: 6 } }), "ready");
  assert.equal(testState({ updatedAt: 5, feedback: { verdict: "needs-work", at: 6 } }), "needs-work");
});

import { whoseMove, workState, issuesIn, bareSubject, seededBooks, seededText, packageNames } from "./lib.mjs";

test("workState", () => {
  assert.equal(workState({ dirty: 2, ahead: 1, landed: { where: "dev" } }), "uncommitted");
  assert.equal(workState({ dirty: 0, ahead: 3, landed: { where: "dev" } }), "landed");
  assert.equal(workState({ dirty: 0, ahead: 1, pr: { state: "MERGED" } }), "landed");
  assert.equal(workState({ dirty: 0, ahead: 1, pr: { state: "CLOSED" } }), "unlanded");
  assert.equal(workState({ dirty: 0, ahead: 0 }), "none");
});

test("issuesIn and bareSubject", () => {
  assert.deepEqual(issuesIn("Player bar: toggle (#313)"), [313]);
  assert.deepEqual(issuesIn("Phone: Continue card (#246) (#250)"), [246, 250]);
  assert.deepEqual(issuesIn("dev-promote: reflow a comment"), []);
  assert.equal(bareSubject("Phone: Continue card (#246) (#250)"), "Phone: Continue card");
  assert.equal(bareSubject("No issue"), "No issue");
});

test("whoseMove", () => {
  const now = 10 * 86400_000;
  const s = (minsAgo) => ({ modified: now - minsAgo * 60_000 });
  const own = { dirty: 0, ahead: 2 };
  assert.equal(whoseMove({ testState: "ready", session: s(5000) }, now), "you");
  assert.equal(whoseMove({ testState: "ready", session: s(60), ...{ dirty: 0, ahead: 1, landed: { where: "dev" } } }, now), "done");
  assert.equal(whoseMove({ testState: "needs-work" }, now), "agent");
  assert.equal(whoseMove({ testState: "none", session: s(3), ...own, landed: { where: "dev" } }, now), "done");
  assert.equal(whoseMove({ testState: "ready", session: s(3), ...own, landed: { where: "dev" } }, now), "done");
  assert.equal(whoseMove({ testState: "needs-work", session: s(3), ...own, landed: { where: "dev" } }, now), "done");
  assert.equal(whoseMove({ testState: "none", session: s(60), ...own }, now), "open");
  assert.equal(whoseMove({ testState: "none", session: s(60), dirty: 4, ahead: 0 }, now), "open");
  assert.equal(whoseMove({ testState: "none", session: s(60), ...own, landed: { where: "dev" } }, now), "done");
  assert.equal(whoseMove({ testState: "good", session: s(60), ...own, landed: { where: "main" } }, now), "done");
  assert.equal(whoseMove({ testState: "good", session: s(60), ...own }, now), "good");
  assert.equal(whoseMove({ testState: "none", session: s(60), ...own, pr: { state: "MERGED" } }, now), "done");
  assert.equal(whoseMove({ testState: "none", dirty: 0, ahead: 0 }, now), "empty");
  assert.equal(whoseMove({ name: "main", testState: "none" }, now), "pinned");
  assert.equal(whoseMove({ name: "dev", branch: "dev", testState: "none" }, now), "pinned");
  assert.equal(whoseMove({ name: "kotoba-dev-2", branch: "dev", testState: "none", session: s(4000) }, now), "pinned");
  assert.equal(whoseMove({ name: "dev", branch: "dev-tools", testState: "none", dirty: 0, ahead: 0 }, now), "empty");
});

import { VOICE_MODELS, modelPorts, wantedModels } from "./lib.mjs";

test("modelPorts: one port each, just below the Kokoro engine's", () => {
  assert.deepEqual(modelPorts(7099), { kitten: 7096, zonos: 7097, voxcpm: 7098 });
  assert.deepEqual(Object.keys(modelPorts(7099)), Object.keys(VOICE_MODELS));
});

test("wantedModels: the voice models any api wants, Kokoro and unknown ids left out", () => {
  const got = wantedModels([{ engines: ["kokoro", "kitten"] }, null, { engines: ["zonos", "kitten", "nope"] }, { oops: 1 }]);
  assert.deepEqual([...got].sort(), ["kitten", "zonos"]);
  assert.equal(wantedModels([]).size, 0);
});

test("the hub's pages take their parts from hub.css instead of copying them", () => {
  const read = (f) => readFileSync(new URL(f, import.meta.url), "utf8");
  for (const page of ["ui.html", "phone.html"]) {
    const html = read(page);
    assert.match(html, /<link rel="stylesheet" href="[^"]*hub\.css">/, `${page} links hub.css`);
    const css = /<style>([\s\S]*?)<\/style>/.exec(html)[1].replace(/\/\*[\s\S]*?\*\//g, "");
    const own = [...css.matchAll(/(?:^|[}])\s*([^{}@]+)\{/g)].flatMap((m) => m[1].split(",")).map((x) => x.trim());
    const copies = own.filter((x) => /^(button|\.dot|\.tabs|\.switch|dialog|pre)(?![\w-])[^\s>+~]*$/.test(x));
    assert.deepEqual(copies, [], `${page} restyles a part: make it a variant in hub.css`);
  }
});

test("seeded: the test books a worktree was given", () => {
  assert.deepEqual(seededBooks(seededText("/x/library", ["a.epub", "b.pdf"])), ["a.epub", "b.pdf"]);
  assert.equal(seededBooks("library /x/library\n").length, 5); // from before the names were kept
  assert.equal(seededBooks("already had a library\n"), null);
  assert.equal(seededBooks("copied (copy-real)\n"), null);
});

test("packageNames: a new package counts, a new version doesn't", () => {
  const file = (v) => `# comment\nsimplemma==${v} \\\n    --hash=sha256:ab==\nuvicorn[standard]==1.0 ; python_version > "3"\n`;
  assert.deepEqual(packageNames(file("1.0")), ["simplemma", "uvicorn"]);
  assert.deepEqual(packageNames(file("1.0")), packageNames(file("2.0")));
});

test("the hub runs the same voice models as the desktop app", async () => {
  const { default: list } = await import("../../apps/desktop/src/enginelist.js");
  assert.deepEqual(VOICE_MODELS, Object.fromEntries(list.offeredModels({ platform: "linux" }).map((id) => [id, list.engineModule(id)])));
});
