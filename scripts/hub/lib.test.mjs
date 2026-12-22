// node --test scripts/hub/
import test from "node:test";
import assert from "node:assert/strict";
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
  assert.equal(nameFor("/w/Kotoba", "/w/Kotoba"), "main");
  assert.equal(nameFor("/w/Kotoba-player-bar-regroup", "/w/Kotoba"), "player-bar-regroup");
  assert.equal(nameFor("/w/kotoba-chaos-3/src", "/w/Kotoba"), "chaos-3");
  assert.equal(nameFor("/w/My_Thing", "/w/Kotoba"), "my-thing");
});

test("uniqueNames", () => {
  assert.deepEqual(uniqueNames(["a", "b", "a"]), ["a", "b", "a-2"]);
});

test("assignSlots keeps known slots and fills gaps", () => {
  assert.deepEqual(assignSlots(["a", "b", "c"], { b: 0, gone: 2 }), { b: 0, gone: 2, a: 1, c: 3 });
  assert.deepEqual(portsFor(3, 7100), { vite: 7106, api: 7107 });
});

test("routeHost", () => {
  assert.deepEqual(routeHost("localhost:7000", 7000), { kind: "hub" });
  assert.deepEqual(routeHost("127.0.0.1:7000", 7000), { kind: "hub" });
  assert.deepEqual(routeHost("Main.localhost:7000", 7000), { kind: "worktree", name: "main" });
  assert.equal(routeHost("main.localhost:7001", 7000), null);
  assert.equal(routeHost("evil.example:7000", 7000), null);
  assert.equal(routeHost("a.b.localhost:7000", 7000), null);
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
