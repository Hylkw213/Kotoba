"use strict";

// The nightly backups of an always-on server (issue #166), and the backup
// files the web interface can reach.

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { Readable } = require("node:stream");

const { createBackups, clock } = require("../src/server/backups");

function setup({ books = 2, at = "2026-12-27T01:59:00Z" } = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-backups-"));
  const s = { settings: { timeZone: "Europe/Amsterdam" }, calls: [], state: "idle", now: Date.parse(at), fail: null, down: false };
  const call = async (method, route, json) => {
    if (s.down) throw new Error("ECONNREFUSED");
    s.calls.push([method, route, json]);
    if (route === "/api/backup/estimate") return { status: 200, body: { books } };
    if (route === "/api/backup/create") {
      if (s.fail) return { status: 400, body: { detail: s.fail } };
      fs.writeFileSync(json.path, "zip");
      s.state = "done";
    }
    if (route === "/api/backup/inspect" && fs.readFileSync(json.path, "utf8") !== "zip") return { status: 400, body: { detail: "This isn't a Kotoba backup." } };
    return { status: 200, body: { state: s.state, books, library_folder: "/home/kotoba/Books" } };
  };
  const backups = createBackups({
    dir,
    call,
    readSettings: () => s.settings,
    writeSettings: (patch) => (s.settings = { ...s.settings, ...patch }),
    now: () => s.now,
    pollMs: 1,
  });
  return { dir, s, backups, files: () => fs.readdirSync(dir).sort() };
}

const HOUR = 3600 * 1000;

test("one a night at the chosen hour, local time; the oldest go", async () => {
  const { s, dir, backups, files } = setup();
  fs.writeFileSync(path.join(dir, "mine.zip"), "zip");
  s.settings.backups = { keep: 2 };
  await backups.tick(); // 02:59 in Amsterdam
  assert.deepEqual(files(), ["mine.zip"]);
  for (let night = 0; night < 3; night++) {
    s.now += 2 * 60 * 1000;
    await backups.tick();
    await backups.tick();
    s.now += 24 * HOUR - 2 * 60 * 1000;
  }
  assert.deepEqual(files(), ["kotoba-nightly-2026-12-28-030100.zip", "kotoba-nightly-2026-12-29-030100.zip", "mine.zip"]);
});

test("not while a restore waits, for an empty library or when off; a failure is tried again an hour later", async () => {
  const empty = setup({ books: 0, at: "2026-12-27T12:00:00Z" });
  await empty.backups.tick();
  assert.deepEqual(empty.files(), []);

  const { s, backups, files } = setup({ at: "2026-12-27T12:00:00Z" });
  s.down = true; // still starting: no failure
  await backups.tick();
  s.down = false;
  s.state = "ready";
  await backups.tick();
  assert.equal(s.settings.backups, undefined);
  s.state = "idle";
  s.fail = "The disk is full.";
  await backups.tick();
  assert.equal(s.settings.backups.error, "The disk is full.");
  s.fail = null;
  await backups.tick();
  assert.deepEqual(files(), []);
  s.now += HOUR;
  await backups.tick();
  assert.equal(files().length, 1);
  assert.equal(s.settings.backups.error, null);
  s.settings.backups.on = false;
  s.now += 24 * HOUR;
  await backups.tick();
  assert.equal(files().length, 1);
});

test("adding a file: only a backup, never over another or as a nightly one", async () => {
  const { backups, files } = setup();
  const add = (name, content = "zip") => backups.routes["POST /server/backups/add"]({ req: Object.assign(Readable.from([Buffer.from(content)]), { url: `/x?name=${encodeURIComponent(name)}` }) });
  assert.deepEqual(await add("../../etc/pass wd.zip"), { name: "etc_pass wd.zip" });
  assert.deepEqual(await add("a.zip"), { name: "a.zip" });
  assert.deepEqual(await add("a.zip"), { name: "a (2).zip" });
  assert.deepEqual(await add("kotoba-nightly-2026-12-27-030000.zip"), { name: "kotoba-nightly-2026-12-27-030000 (2).zip" });
  await assert.rejects(add("b.zip", "nope"), /isn't a Kotoba backup/);
  assert.equal(files().length, 4);
});

test("only backup files can be reached", async () => {
  const { dir, backups } = setup();
  fs.writeFileSync(path.join(path.dirname(dir), "outside.zip"), "zip");
  for (const arg of ["../outside.zip", "", ".adding-1.zip", "gone.zip", "a.txt"]) {
    await assert.rejects(backups.routes["DELETE /server/backups/*"]({ arg }), { status: 404 }, arg);
  }
});

test("the clock follows the time zone, also at midnight", () => {
  assert.deepEqual(clock(Date.parse("2026-06-30T22:00:05Z"), "Europe/Amsterdam"), { day: "2026-07-01", hour: 0, stamp: "2026-07-01-000005" });
});
