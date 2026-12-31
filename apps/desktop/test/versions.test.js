"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { createVersions, parseReleaseList, schemaFit, shouldClearForced, RELEASES_URL } = require("../src/versions");
const { autoBackup, autoBackupName, pruneAutoBackups } = require("../src/backup");
const { downloadBase } = require("../src/updateinstall");

const rel = (tag, extra = {}) => ({ tag_name: tag, draft: false, prerelease: false, body: `- ${tag}`, assets: [{ name: "release.json" }], ...extra });
const manifest = (version, schema) => ({ version, schema, files: [{ name: `Kotoba-${version}-x86_64.AppImage`, kind: "appimage", size: 3, sha256: "a".repeat(64) }] });

test("the list: releases from 1.0 on with a release.json, newest first", () => {
  const list = parseReleaseList([
    rel("v1.0.0"),
    rel("v1.10.0"),
    rel("v1.2.0"),
    rel("v0.9.0"), // 0.x: no release.json, and left out anyway
    rel("v2.0.0", { prerelease: true }),
    rel("v2.0.0-rc.1"),
    rel("latest-build"),
    rel("v1.3.0", { draft: true }),
    rel("v1.4.0", { assets: [{ name: "Kotoba-1.4.0-x86_64.AppImage" }] }), // no release.json
    rel("v1.5.0", { assets: null }),
    null,
  ]);
  assert.deepEqual(
    list.map((r) => r.version),
    ["1.10.0", "1.2.0", "1.0.0"],
  );
  assert.equal(list[0].url, "https://github.com/Hylkw213/Kotoba/releases/tag/v1.10.0");
  assert.equal(list[0].notes, "• v1.10.0");
  const withTests = [rel("v1.2.0"), rel("test-1.3.0-dev.7", { prerelease: true }), rel("v1.3.0")];
  assert.deepEqual(parseReleaseList(withTests).map((r) => r.version), ["1.3.0", "1.2.0"]);
  assert.deepEqual(
    parseReleaseList(withTests, { testBuilds: true }).map((r) => [r.version, !!r.testBuild]),
    [["1.3.0", false], ["1.3.0-dev.7", true], ["1.2.0", false]],
  );
  assert.deepEqual(parseReleaseList({ message: "rate limited" }), []);
});

test("library formats: same, newer, older, unknown", () => {
  assert.equal(schemaFit(44, 44), "same");
  assert.equal(schemaFit(45, 44), "newer");
  assert.equal(schemaFit(43, 44), "older");
  assert.equal(schemaFit(null, 44), "unknown");
  assert.equal(schemaFit(44, null), "unknown");
});

test("the forced-downgrade flag goes once a version that knows the format runs", () => {
  const on = { allowNewerLibrary: true };
  assert.equal(shouldClearForced(on, { library: { schema: 44, known: 44 } }), true);
  assert.equal(shouldClearForced(on, { library: { schema: 44, known: 46 } }), true);
  assert.equal(shouldClearForced(on, { library: { schema: 46, known: 44 } }), false); // still the forced older one
  assert.equal(shouldClearForced(on, { status: "ok" }), false); // an api without the answer
  assert.equal(shouldClearForced({}, { library: { schema: 44, known: 44 } }), false);
});

// GitHub with releases 1.0.0 (format 40), 1.1.0 (44), 1.2.0 (44), 1.3.0
// (46); this copy is 1.2.0 on a format-44 library.
function setup({ current = "1.2.0", library = 44, backupFails = false, installFails = false, manifestFails = 0 } = {}) {
  const s = { requests: [], steps: [], settings: {} };
  const formats = { "1.0.0": 40, "1.1.0": 44, "1.2.0": 44, "1.3.0": 46 };
  const fetch = async (url) => {
    s.requests.push(url);
    if (url === RELEASES_URL) return { ok: true, status: 200, json: async () => Object.keys(formats).map((v) => rel(`v${v}`)) };
    const v = Object.keys(formats).find((k) => url === `${downloadBase(k)}/release.json`);
    if (v && s.requests.filter((u) => u === url).length <= manifestFails) return { ok: false, status: 503 };
    if (v) return { ok: true, status: 200, json: async () => manifest(v, formats[v]) };
    return { ok: false, status: 404 };
  };
  let st = { phase: "idle" };
  const installer = {
    state: () => st,
    report: (patch) => {
      st = { ...st, ...patch };
      s.steps.push(`report:${patch.phase}`);
    },
    install: async (version) => {
      s.steps.push(`install:${version}`);
      st = { phase: installFails ? "error" : "ready", version };
      return st;
    },
  };
  const versions = createVersions({
    fetch,
    currentVersion: current,
    librarySchema: async () => library,
    installer,
    backup: async (version, { forced }) => {
      s.steps.push(`backup:${version}`);
      s.forced = forced;
      if (backupFails) throw new Error("disk full");
      return `/home/u/Documents/Kotoba backups/kotoba-before-${version}.zip`;
    },
    pruneBackups: async () => void (s.pruned = true),
    discardBackup: async (file) => void (s.discarded = file),
    writeSettings: (patch) => (s.settings = { ...s.settings, ...patch }),
    now: () => 1000,
  });
  return { s, versions };
}

test("nothing is asked of GitHub until the list is wanted", async () => {
  const { s } = setup();
  assert.deepEqual(s.requests, []);
});

test("the list marks the installed version and what each one does to the library", async () => {
  const { s, versions } = setup();
  const { versions: list, librarySchema } = await versions.list();
  assert.equal(librarySchema, 44);
  assert.deepEqual(
    list.map((v) => [v.version, v.schema, v.fit, v.needsForce, v.installed]),
    [
      ["1.3.0", 46, "newer", false, false],
      ["1.2.0", 44, "same", false, true],
      ["1.1.0", 44, "same", false, false],
      ["1.0.0", 40, "older", true, false],
    ],
  );
  assert.equal(s.requests[0], RELEASES_URL);
});

test("a newer version installs, with a backup first", async () => {
  const { s, versions } = setup();
  const st = await versions.install("1.3.0"); // newer: also without the list (the Install button)
  assert.equal(st.phase, "ready");
  assert.deepEqual(s.steps, ["report:backup", "backup:1.3.0", "install:1.3.0"]);
  assert.equal(st.backup, "/home/u/Documents/Kotoba backups/kotoba-before-1.3.0.zip");
  assert.equal(s.settings.allowNewerLibrary, undefined);
});

test("an older version with the same format installs normally, with a backup first", async () => {
  const { s, versions } = setup();
  await assert.rejects(versions.install("1.1.0"), /Show all versions first/);
  await versions.list();
  const st = await versions.install("1.1.0");
  assert.equal(st.phase, "ready");
  assert.deepEqual(s.steps, ["report:backup", "backup:1.1.0", "install:1.1.0"]);
  assert.equal(s.settings.allowNewerLibrary, undefined);
});

test("an older library format can't be installed without typing the version", async () => {
  const { s, versions } = setup();
  await versions.list();
  for (const confirm of [undefined, null, "", "1.0", "1.0.0 ", "yes", true]) {
    await assert.rejects(versions.install("1.0.0", { confirm: /** @type {any} */ (confirm) }), /Type 1\.0\.0 to confirm/);
  }
  assert.deepEqual(s.steps, []); // no backup, no download
  assert.equal(s.settings.allowNewerLibrary, undefined);
});

test("a forced downgrade: backup, install, then the flag the older app starts with", async () => {
  const { s, versions } = setup();
  await versions.list();
  const st = await versions.install("1.0.0", { confirm: "1.0.0" });
  assert.equal(st.phase, "ready");
  assert.deepEqual(s.steps, ["report:backup", "backup:1.0.0", "install:1.0.0"]);
  assert.equal(s.settings.allowNewerLibrary, true);
  assert.equal(s.forced, true); // its backup is never cleaned up
  assert.deepEqual(s.settings.forcedDowngrade, { version: "1.0.0", backup: "/home/u/Documents/Kotoba backups/kotoba-before-1.0.0.zip", at: 1000 });
});

test("the backup of an install that didn't work goes again", async () => {
  const { s, versions } = setup({ installFails: true });
  assert.equal((await versions.install("1.3.0")).phase, "error");
  assert.equal(s.discarded, "/home/u/Documents/Kotoba backups/kotoba-before-1.3.0.zip");
  assert.ok(!s.pruned);
  const ok = setup();
  await ok.versions.install("1.3.0");
  assert.equal(ok.s.discarded, undefined);
  assert.ok(ok.s.pruned);
});

test("a failed backup installs nothing", async () => {
  const { s, versions } = setup({ backupFails: true });
  await versions.list();
  const st = await versions.install("1.0.0", { confirm: "1.0.0" });
  assert.equal(st.phase, "error");
  assert.ok(!s.pruned);
  assert.match(st.error, /backup before installing failed.*disk full/);
  assert.deepEqual(s.steps, ["report:backup", "backup:1.0.0", "report:error"]);
  assert.equal(s.settings.allowNewerLibrary, undefined);
});

test("a library whose format isn't known: going back counts as older, a newer version is fine", async () => {
  const { versions } = setup({ library: null });
  const { versions: list } = await versions.list();
  assert.deepEqual(
    list.map((v) => [v.version, v.needsForce]),
    [["1.3.0", false], ["1.2.0", true], ["1.1.0", true], ["1.0.0", true]],
  );
});

test("the automatic backup waits until the api is done, and reports a failure", async () => {
  const calls = [];
  const states = ["running", "running", "done"];
  const mkdirs = [];
  const fs = { mkdir: async (d) => mkdirs.push(d) };
  const file = await autoBackup({
    request: async (p, json) => (calls.push([p, json]), { status: 202, body: {} }),
    get: async () => ({ status: 200, body: { state: states.shift() } }),
    dir: "/docs/Kotoba backups",
    name: "kotoba-before-1.0.0.zip",
    sleep: async () => {},
    fs,
  });
  assert.equal(file, "/docs/Kotoba backups/kotoba-before-1.0.0.zip");
  assert.deepEqual(mkdirs, ["/docs/Kotoba backups"]);
  assert.deepEqual(calls, [["/api/backup/create", { path: file, include_audio: false, include_library: false, window_settings: {} }]]);
  await assert.rejects(
    autoBackup({
      request: async () => ({ status: 202, body: {} }),
      get: async () => ({ status: 200, body: { state: "failed", error: "No space left" } }),
      dir: "/d",
      name: "b.zip",
      sleep: async () => {},
      fs,
    }),
    /No space left/,
  );
  await assert.rejects(
    autoBackup({ request: async () => ({ status: 409, body: { detail: "A backup or restore is already running." } }), get: async () => ({}), dir: "/d", name: "b.zip", fs }),
    /already running/,
  );
});

test("old automatic backups go; the last one from a release, forced ones and the user's own stay", async () => {
  const fs = require("node:fs");
  const path = require("node:path");
  const dir = fs.mkdtempSync(path.join(require("node:os").tmpdir(), "kotoba-prune-"));
  const day = (d) => new Date(2027, 0, d, 9, 5);
  const name = (version, current, d, forced = false) => autoBackupName({ version, current, forced, date: day(d) });
  assert.equal(name("1.2.0-dev.7", "1.1.0", 3), "kotoba-before-1.2.0-dev.7-from-1.1.0-2027-01-03-090500.zip");
  const kept = [
    name("1.2.0-dev.7", "1.1.0", 3), // the way back to 1.1.0
    name("1.0.0", "1.1.0", 1, true),
    "kotoba-backup-2027-01-01.zip",
    "kotoba-before-the-move.zip",
    "kotoba-before-1.0.5-2027-01-01-0905.zip", // passed as `keep`
    ...[6, 7, 8, 9, 10].map((d) => name(`1.2.0-dev.${d + 5}`, `1.2.0-dev.${d + 4}`, d)),
  ];
  const gone = ["kotoba-before-1.1.0-2027-01-02-0905.zip", name("1.2.0-dev.9", "1.2.0-dev.8", 4), name("1.2.0-dev.10", "1.2.0-dev.9", 5)];
  for (const f of [...kept, ...gone]) fs.writeFileSync(path.join(dir, f), "");
  await pruneAutoBackups({ dir, keep: [path.join(dir, "kotoba-before-1.0.5-2027-01-01-0905.zip")] });
  assert.deepEqual(fs.readdirSync(dir).sort(), kept.sort());
  await pruneAutoBackups({ dir: path.join(dir, "missing") }); // never throws
});

test("one answer GitHub didn't give is asked for again, and never blocks a newer version", async () => {
  for (const [fails, library, fit] of /** @type {[number, number | null, string][]} */ ([[1, 44, "newer"], [9, 44, "unknown"], [0, null, "unknown"]])) {
    const { s, versions } = setup({ library, manifestFails: fails });
    const { versions: list } = await versions.list();
    const [newer, , older] = list;
    assert.deepEqual([newer.version, newer.fit, newer.needsForce], ["1.3.0", fit, false]);
    assert.equal((await versions.install("1.3.0")).phase, "ready");
    assert.equal(s.settings.allowNewerLibrary, undefined);
    // Going back without knowing the format still needs the confirmation.
    if (fit === "unknown") {
      assert.equal(older.needsForce, true);
      await assert.rejects(versions.install(older.version), /Type 1\.1\.0/);
    }
  }
});

test("the automatic backup keeps waiting for an api that is too busy to answer, not for one that is gone", async () => {
  const run = (get) => autoBackup({ request: async () => ({ status: 202, body: {} }), get, dir: "/d", name: "b.zip", sleep: async () => {}, fs: { mkdir: async () => {} } });
  let n = 0;
  const busy = async () => {
    if (++n % 4) throw new Error("timeout");
    return { status: 200, body: { state: n < 30 ? "running" : "done" } };
  };
  assert.equal(await run(busy), "/d/b.zip");
  await assert.rejects(run(async () => { throw new Error("timeout"); }), /timeout/);
});

test("cancelling during the backup stops it and installs nothing", async () => {
  const asked = [];
  const removed = [];
  let st = /** @type {any} */ ({ phase: "idle" });
  let versions = /** @type {any} */ (null);
  versions = createVersions({
    fetch: async () => assert.fail("nothing is downloaded"),
    currentVersion: "1.0.0",
    librarySchema: async () => 1,
    installer: { state: () => st, report: (p) => (st = { ...st, ...p }), cancel: () => st, install: async () => assert.fail("not installed") },
    backup: (_v, { signal }) =>
      autoBackup({
        signal,
        request: async (p) => (asked.push(p), { status: 202, body: {} }),
        get: async () => (versions.cancel(), { status: 200, body: { state: "running" } }),
        dir: "/d",
        name: "b.zip",
        sleep: async () => {},
        fs: { mkdir: async () => {}, rm: async (f) => removed.push(f) },
      }),
    writeSettings: () => {},
  });
  assert.equal((await versions.install("1.1.0")).phase, "idle");
  assert.deepEqual(asked, ["/api/backup/create", "/api/backup/cancel"]);
  assert.deepEqual(removed, ["/d/b.zip"]);
});
