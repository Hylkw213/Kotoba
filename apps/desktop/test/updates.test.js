"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { createUpdates, isNewer, isTestVersion, parseRelease, plainNotes, installedBy, LATEST_URL, TEST_MANIFEST_URL, WEEK_MS } = require("../src/updates");

const release = (tag, extra = {}) => ({ tag_name: tag, draft: false, prerelease: false, body: "- **New** thing", ...extra });

// A checker on a fake clock: advance(ms) fires whatever timer comes due.
function setup({ settings = {}, answer = release("v0.3.0"), version = "0.2.0" } = {}) {
  const s = { settings, answer, requests: [], found: [], time: 1_800_000_000_000, timer: null };
  const updates = createUpdates({
    fetch: async (url, opts) => {
      s.requests.push({ url, opts });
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
const TEST_MANIFEST = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/latest-build/release.json"), "utf8"));

// A fake GitHub answering both the latest release and latest-build's release.json.
function withTestBuilds({ settings = {}, version = "1.2.0", stable = release("v1.2.0"), test = TEST_MANIFEST } = {}) {
  const s = { settings, requests: [] };
  const updates = createUpdates({
    fetch: async (url, opts) => {
      s.requests.push({ url, opts });
      if (url === LATEST_URL) return { ok: true, status: 200, json: async () => stable };
      if (url === TEST_MANIFEST_URL) return test ? { ok: true, status: 200, json: async () => test } : { ok: false, status: 404 };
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
    [LATEST_URL, TEST_MANIFEST_URL],
  );
  assert.equal(st.available.version, "1.3.0-dev.7");
  assert.equal(st.available.testBuild, true);
  assert.equal(st.available.url, "https://github.com/Hylkw213/Kotoba/releases/tag/latest-build");
  for (const { opts } of s.requests) assert.equal(opts.headers["User-Agent"], "Kotoba");
});

test("a release newer than the test build wins; no test build is fine", async () => {
  let { updates } = withTestBuilds({ version: "1.2.0", stable: release("v1.3.0"), settings: { updates: { testBuilds: true } } });
  assert.equal((await updates.check()).available.version, "1.3.0");
  ({ updates } = withTestBuilds({ test: null, settings: { updates: { testBuilds: true } } }));
  assert.equal((await updates.check()).available, null);
  ({ updates } = withTestBuilds({ test: { ...TEST_MANIFEST, version: "1.3.0" }, settings: { updates: { testBuilds: true } } }));
  assert.equal((await updates.check()).available, null); // not a test build's version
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
  assert.ok(!s.requests.some((r) => r.url === TEST_MANIFEST_URL));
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
