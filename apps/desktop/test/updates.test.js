"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { createUpdates, isNewer, isTestVersion, parseRelease, plainNotes, installedBy, parseTestBuilds, notesSince, LATEST_URL, LIST_URL, DAY_MS, WEEK_MS } = require("../src/updates");

const release = (tag, extra = {}) => ({ tag_name: tag, draft: false, prerelease: false, body: "- **New** thing", ...extra });

// A checker on a fake clock: advance(ms) fires whatever timer comes due.
function setup({ settings = {}, answer = release("v0.3.0"), version = "0.2.0" } = {}) {
  const s = { settings, answer, requests: [], found: [], time: 1_800_000_000_000, timer: null };
  const updates = createUpdates({
    fetch: async (url, opts) => {
      // `requests` counts the checks: the list that follows a found release
      // (for its notes) has tests of its own below.
      if (url === LATEST_URL || (s.settings.updates || {}).testBuilds) s.requests.push({ url, opts });
      if (s.answer instanceof Error) throw s.answer;
      return s.answer.status ? { ok: false, status: s.answer.status } : { ok: true, status: 200, json: async () => s.answer };
    },
    readSettings: () => s.settings,
    writeSettings: (patch) => (s.settings = { ...s.settings, ...patch }),
    currentVersion: version,
    onFound: (r) => s.found.push(r.version),
    now: () => s.time,
    setTimer: (fn, ms) => (s.timer = { fn, at: s.time + ms }),
    clearTimer: () => (s.timer = null),
  });
  s.advance = async (ms) => {
    const end = s.time + ms;
    while (s.timer && s.timer.at <= end) {
      const t = s.timer;
      s.timer = null;
      s.time = t.at;
      await t.fn();
    }
    s.time = end;
  };
  return { s, updates };
}

test("with the option off no request is ever made", async () => {
  for (const settings of [{}, { updates: { weekly: false } }, { updates: { weekly: "yes" } }, { updates: null }]) {
    const { s, updates } = setup({ settings });
    updates.start();
    updates.state();
    await s.advance(10 * WEEK_MS);
    assert.equal(s.requests.length, 0);
    assert.equal(s.timer, null);
  }
});

test("turned off again, the weekly check stops", async () => {
  const { s, updates } = setup({ settings: { updates: { weekly: true } } });
  updates.start();
  await s.advance(60_000);
  assert.equal(s.requests.length, 1);
  updates.setWeekly(false);
  await s.advance(10 * WEEK_MS);
  assert.equal(s.requests.length, 1);
});

test("weekly: checks once a week, also across restarts", async () => {
  const { s, updates } = setup();
  updates.start();
  updates.setWeekly(true);
  await s.advance(WEEK_MS - 1);
  assert.equal(s.requests.length, 1);
  assert.deepEqual(s.found, ["0.3.0"]);
  updates.stop();
  updates.start();
  await s.advance(WEEK_MS);
  assert.equal(s.requests.length, 2);
});

test("weekly without a connection: no message, tried again later", async () => {
  const { s, updates } = setup({ settings: { updates: { weekly: true } }, answer: new Error("ENOTFOUND") });
  updates.start();
  await s.advance(60_000);
  assert.equal(s.requests.length, 1);
  assert.equal(updates.state().checkedAt, null);
  s.answer = release("v0.3.0");
  await s.advance(24 * 3600 * 1000);
  assert.equal(s.requests.length, 2);
  assert.deepEqual(s.found, ["0.3.0"]);
});

test("the button finds a new version, without turning the weekly check on", async () => {
  const { s, updates } = setup();
  const state = await updates.check();
  assert.deepEqual(state.available, {
    version: "0.3.0",
    url: "https://github.com/Hylkw213/Kotoba/releases/tag/v0.3.0",
    notes: "• New thing",
    skipped: false,
  });
  assert.equal(state.weekly, false);
  assert.deepEqual(s.found, []);
});

test("two presses share one request", async () => {
  const { s, updates } = setup();
  await Promise.all([updates.check(), updates.check()]);
  assert.equal(s.requests.length, 1);
});

test("the request says nothing about the user or this copy", async () => {
  const { s, updates } = setup();
  await updates.check();
  const { url, opts } = s.requests[0];
  assert.equal(url, LATEST_URL);
  assert.equal(opts.credentials, "omit");
  assert.equal(opts.body, undefined);
  assert.equal(opts.headers["User-Agent"], "Kotoba");
  assert.ok(!JSON.stringify(opts.headers).includes("0.2.0"));
});

test("friendly messages when offline or when GitHub refuses", async () => {
  await assert.rejects(setup({ answer: new Error("net::ERR_INTERNET_DISCONNECTED") }).updates.check(), /Check your internet connection/);
  await assert.rejects(setup({ answer: { status: 403 } }).updates.check(), /Try again later/);
});

test("pre-releases, drafts and other tags are ignored", async () => {
  for (const answer of [
    release("latest-build"),
    release("latest-build", { prerelease: true }),
    release("v9.0.0", { prerelease: true }),
    release("v9.0.0", { draft: true }),
    release("v9.0.0-rc.1"),
    release("v0.2.0"),
    release("v0.1.9"),
    {},
  ]) {
    assert.equal((await setup({ answer }).updates.check()).available, null);
  }
});

test("a found version is forgotten once it's installed", async () => {
  const { s, updates } = setup();
  await updates.check();
  assert.equal(setup({ settings: s.settings }).updates.state().available.version, "0.3.0");
  assert.equal(setup({ settings: s.settings, version: "0.3.0" }).updates.state().available, null);
});

test("isNewer compares numbers, not text", () => {
  assert.ok(isNewer("0.10.0", "0.9.1"));
  assert.ok(isNewer("v1.0.0", "0.99.99"));
  assert.ok(!isNewer("0.2.0", "0.2.0"));
  assert.ok(!isNewer("latest-build", "0.2.0"));
});

test("notes: markup and checksums gone, wrapped lines joined", () => {
  const body = "Summary of\r\nthe release.\r\n\r\n### Fixes\r\n- **One** fix,\r\n  see [the docs](https://x.y)\r\n- `two`\r\n\r\n### SHA-256\r\n\r\n```\r\nabc  file\r\n```";
  assert.equal(plainNotes(body), "Summary of the release.\n\nFixes\n\n• One fix, see the docs\n• two");
  assert.equal(parseRelease(release("v1.0.0", { body: null })).notes, "");
});

test("installedBy: only the AUR package's marker counts", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-updates-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  assert.equal(installedBy(dir), null);
  fs.writeFileSync(path.join(dir, "package-type"), "deb");
  assert.equal(installedBy(dir), null);
  fs.writeFileSync(path.join(dir, "package-type"), "aur\n");
  assert.equal(installedBy(dir), "aur");
});

// ---- test builds (#321) ----
const testRelease = (version, extra = {}) => release(`test-${version}`, { prerelease: true, assets: [{ name: "release.json" }], ...extra });

// A fake GitHub answering both the latest release and the list of releases.
function withTestBuilds({ settings = {}, version = "1.2.0", stable = release("v1.2.0"), list = [testRelease("1.3.0-dev.7"), release("v1.2.0")] } = {}) {
  const s = { settings, requests: [] };
  const updates = createUpdates({
    fetch: async (url, opts) => {
      s.requests.push({ url, opts });
      if (url === LATEST_URL) return { ok: true, status: 200, json: async () => stable };
      if (url === LIST_URL) return { ok: true, status: 200, json: async () => list };
      return { ok: false, status: 404 };
    },
    readSettings: () => s.settings,
    writeSettings: (patch) => (s.settings = { ...s.settings, ...patch }),
    currentVersion: version,
  });
  return { s, updates };
}

test("test builds are hidden by default, and nothing asks for them", async () => {
  const { s, updates } = withTestBuilds();
  assert.equal(updates.state().testBuilds, false);
  const st = await updates.check();
  assert.equal(st.available, null);
  assert.deepEqual(
    s.requests.map((r) => r.url),
    [LATEST_URL],
  );
});

test("shown, the newer test build is offered, marked as one", async () => {
  const { s, updates } = withTestBuilds();
  updates.setTestBuilds(true);
  const st = await updates.check();
  assert.deepEqual(
    s.requests.map((r) => r.url),
    [LATEST_URL, LIST_URL],
  );
  assert.equal(st.available.version, "1.3.0-dev.7");
  assert.equal(st.available.testBuild, true);
  assert.equal(st.available.url, "https://github.com/Hylkw213/Kotoba/releases/tag/test-1.3.0-dev.7");
  assert.equal(st.available.notes, "• New thing");
  for (const { opts } of s.requests) assert.equal(opts.headers["User-Agent"], "Kotoba");
});

test("a release newer than the test build wins; no test build is fine", async () => {
  let { updates } = withTestBuilds({ version: "1.2.0", stable: release("v1.3.0"), settings: { updates: { testBuilds: true } } });
  assert.equal((await updates.check()).available.version, "1.3.0");
  ({ updates } = withTestBuilds({ list: [], settings: { updates: { testBuilds: true } } }));
  assert.equal((await updates.check()).available, null);
});

test("turned off, test builds are hidden again and nothing is downgraded", async () => {
  const { s, updates } = withTestBuilds({ version: "1.3.0-dev.7", stable: release("v1.2.0") });
  updates.setTestBuilds(true);
  await updates.check();
  let st = updates.setTestBuilds(false);
  assert.equal(st.testBuilds, false);
  assert.equal(st.available, null); // 1.2.0 is older than the test build in use
  assert.equal(st.isTestBuild, true);
  s.requests.length = 0;
  await updates.check();
  assert.ok(!s.requests.some((r) => r.url === LIST_URL));
  // A release after the test build is offered as normal.
  st = await withTestBuilds({ version: "1.3.0-dev.7", stable: release("v1.3.0") }).updates.check();
  assert.equal(st.available.version, "1.3.0");
});

test("pre-release ordering: 1.0.0 < 1.1.0-dev.5 < 1.1.0-dev.6 < 1.1.0", () => {
  assert.ok(isNewer("1.1.0-dev.5", "1.0.0"));
  assert.ok(!isNewer("1.1.0-dev.5", "1.1.0"));
  assert.ok(isNewer("1.1.0", "1.1.0-dev.5"));
  assert.ok(isNewer("1.1.0-dev.6", "1.1.0-dev.5"));
  assert.ok(isNewer("1.1.0-dev.10", "1.1.0-dev.9"));
  assert.ok(!isNewer("1.1.0-dev.5", "1.1.0-dev.5"));
  assert.ok(!isNewer("1.1.0-rc.1", "1.0.0"));
  assert.ok(isTestVersion("1.1.0-dev.5") && !isTestVersion("1.1.0"));
});

test("the newest published test build is picked, whatever the list's order", () => {
  const list = parseTestBuilds([
    testRelease("1.3.0-dev.9"),
    testRelease("1.3.0-dev.10"),
    testRelease("1.4.0-dev.12", { draft: true }), // still being uploaded
    testRelease("1.4.0-dev.13", { assets: [] }),
    testRelease("1.4.0-dev.14", { prerelease: false }),
    release("v1.4.0-dev.15", { prerelease: true, assets: [{ name: "release.json" }] }),
    release("test-1.4.0", { prerelease: true, assets: [{ name: "release.json" }] }),
    release("latest-build", { prerelease: true, assets: [{ name: "release.json" }] }),
    null,
  ]);
  assert.deepEqual(
    list.map((r) => r.version),
    ["1.3.0-dev.10", "1.3.0-dev.9"],
  );
  assert.deepEqual(parseTestBuilds({ message: "rate limited" }), []);
});

test("with test builds on, the automatic check is daily and says each version once", async () => {
  const { s, updates } = setup({ settings: { updates: { weekly: true, testBuilds: true } }, answer: [testRelease("0.3.0-dev.7")] });
  updates.start();
  await s.advance(3 * DAY_MS + 60_000);
  assert.equal(s.requests.length, 4 * 2);
  assert.deepEqual(s.found, ["0.3.0-dev.7"]);
  s.answer = [testRelease("0.3.0-dev.8")];
  await s.advance(DAY_MS);
  assert.deepEqual(s.found, ["0.3.0-dev.7", "0.3.0-dev.8"]);
});

test("notes: every test build since this copy, once each", () => {
  const build = (n, ...changes) =>
    testRelease(`1.3.0-dev.${n}`, {
      body: `A test build.\n\n### Since the last test build\n\n${changes.map((c) => `- ${c}`).join("\n")}\n\n### Since Kotoba 1.2.0\n\n- **Everything**\n\nBuilt from commit abc.`,
    });
  const list = [build(9, "Nine"), build(8, "Eight", "Shared"), build(7, "Seven", "Shared"), build(6, "Six"), release("v1.2.0")];
  assert.equal(notesSince(list, "1.3.0-dev.9", "1.3.0-dev.6"), "A test build.\n\nSince your version (1.3.0-dev.6)\n\n• Nine\n• Eight\n• Shared\n• Seven");
  // This copy is no longer listed, or is the release itself: everything since the release.
  for (const current of ["1.3.0-dev.5", "1.2.0"]) {
    const notes = notesSince(list, "1.3.0-dev.9", current);
    assert.match(notes, /Since Kotoba 1\.2\.0\n\n• Everything/);
    assert.ok(!notes.includes("last test build"), notes);
  }
  // An older release also gets the notes of the one it missed.
  assert.match(notesSince(list, "1.3.0-dev.9", "1.1.0"), /• Everything[\s\S]*Kotoba 1\.2\.0\n\n• New thing/);
  assert.equal(notesSince(null, "1.3.0-dev.9", "1.2.0"), null);
});

test("notes: releases in between are in there too, and a failed list doesn't matter", async () => {
  const list = [release("v1.4.0", { body: "- Four" }), release("v1.3.0", { body: "- Three" }), release("v1.2.0", { body: "- Two" }), testRelease("1.5.0-dev.1")];
  const { s, updates } = withTestBuilds({ stable: list[0], list });
  assert.equal((await updates.check()).available.notes, "Kotoba 1.4.0\n\n• Four\n\nKotoba 1.3.0\n\n• Three");
  assert.deepEqual(s.requests.map((r) => r.url), [LATEST_URL, LIST_URL]);
  const offline = withTestBuilds({ stable: list[0], list: /** @type {any} */ (null) });
  assert.equal((await offline.updates.check()).available.notes, "• Four");
});

test("a skipped version gives no notice, until a newer one is found", async () => {
  const { s, updates } = setup({ settings: { updates: { weekly: true } } });
  assert.equal((await updates.check()).available.skipped, false);
  assert.equal(updates.skip("0.3.0").available.skipped, true);
  updates.start();
  await s.advance(2 * WEEK_MS);
  assert.deepEqual(s.found, []);
  s.answer = release("v0.4.0");
  await s.advance(WEEK_MS);
  assert.deepEqual(s.found, ["0.4.0"]);
  assert.equal(updates.state().available.skipped, false);
  updates.skip("0.4.0");
  assert.equal(updates.skip(null).available.skipped, false);
});

test("an automatic check that failed is tried again soon, then less and less often", async () => {
  const { s, updates } = setup({ settings: { updates: { weekly: true } }, answer: new Error("net::ERR_INTERNET_DISCONNECTED") });
  updates.start();
  await s.advance(30_000);
  assert.equal(s.requests.length, 1);
  await s.advance(2 * 60_000);
  assert.equal(s.requests.length, 2);
  s.answer = release("v0.3.0"); // the connection is back
  await s.advance(4 * 60_000);
  assert.deepEqual(s.found, ["0.3.0"]);
  await s.advance(DAY_MS);
  assert.equal(s.requests.length, 3);

  const off = setup({ settings: { updates: { weekly: true } }, answer: new Error("offline") });
  off.updates.start();
  await off.s.advance(DAY_MS);
  assert.ok(off.s.requests.length <= 12, `${off.s.requests.length} tries in a day without a connection`);
});

test("too many requests from one address: says until when", async () => {
  const ask = (status, headers) =>
    createUpdates({ fetch: async () => ({ ok: false, status, headers: new Headers(headers) }), readSettings: () => ({}), writeSettings: () => {}, currentVersion: "1.0.0" }).check();
  const reset = String(Math.floor(Date.now() / 1000) + 25 * 60 - 5);
  await assert.rejects(ask(403, { "x-ratelimit-remaining": "0", "x-ratelimit-reset": reset }), /too many requests.*in 25 minutes/);
  await assert.rejects(ask(429, { "retry-after": "30" }), /in a minute/);
  await assert.rejects(ask(403, { "x-ratelimit-remaining": "12", "x-ratelimit-reset": reset }), /isn't answering properly/);
});

test("skipping a test build still offers the release that came out as well", () => {
  const updates = { testBuilds: true, skipped: "0.4.0-dev.2", latest: { version: "0.3.0" }, latestTest: { version: "0.4.0-dev.2", testBuild: true } };
  const { updates: u } = setup({ settings: { updates } });
  assert.deepEqual(u.state().available, { version: "0.3.0", skipped: false });
  assert.equal(u.skip(null).available.version, "0.4.0-dev.2");
  // Without a release there, the skipped one stays, to take it back.
  const only = setup({ settings: { updates: { ...updates, latest: { version: "0.2.0" } } } });
  assert.deepEqual([only.updates.state().available.version, only.updates.state().available.skipped], ["0.4.0-dev.2", true]);
});

test("a version that is installed and waits for the next start isn't announced again", async () => {
  let pending = null;
  const found = [];
  const run = async () => {
    /** @type {any} */ let timer;
    let settings = { updates: { weekly: true } };
    const u = createUpdates({
      fetch: async () => ({ ok: true, status: 200, json: async () => release("v0.3.0") }),
      readSettings: () => settings,
      writeSettings: (patch) => (settings = { ...settings, ...patch }),
      currentVersion: "0.2.0",
      installer: { state: () => ({}), pending: () => pending },
      onFound: (r) => found.push(r.version),
      setTimer: (fn) => (timer = fn),
      clearTimer: () => {},
    });
    u.start();
    await timer();
  };
  await run();
  pending = "0.3.0";
  await run();
  assert.deepEqual(found, ["0.3.0"]);
});
