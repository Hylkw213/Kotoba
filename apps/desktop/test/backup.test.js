"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { createBackup, cleanSettings } = require("../src/backup");

function setup({ save, open, answer = { status: 202, body: {} } } = {}) {
  const calls = [];
  const docs = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-backup-"));
  const b = createBackup({
    dialog: {
      showSaveDialog: async (_win, opts) => ({ canceled: !save, filePath: save ? save(opts, docs) : "" }),
      showOpenDialog: async () => ({ canceled: !open, filePaths: open ? [open] : [] }),
    },
    documentsDir: () => docs,
    now: () => new Date(2026, 0, 5),
    request: async (urlPath, json) => {
      calls.push([urlPath, json]);
      return answer;
    },
  });
  return { b, calls, docs };
}

test("create: suggests a dated name and passes only the options on", async () => {
  const { b, calls, docs } = setup({ save: (opts) => opts.defaultPath });
  assert.equal(await b.create(null, { audio: true, library: "yes", path: "/etc/x.zip", windowSettings: { a: "1", b: 2 } }), true);
  assert.deepEqual(calls, [
    ["/api/backup/create", { path: path.join(docs, "kotoba-backup-2026-01-05.zip"), include_audio: true, include_library: false, window_settings: { a: "1" } }],
  ]);
});

test("create: cancelling does nothing; .zip is added, but not over another file", async () => {
  const none = setup();
  assert.equal(await none.b.create(null, {}), false);
  assert.deepEqual(none.calls, []);

  const { b, calls, docs } = setup({ save: (_o, dir) => path.join(dir, "mine") });
  await b.create(null, undefined);
  assert.equal(calls[0][1].path, path.join(docs, "mine.zip"));
  fs.writeFileSync(path.join(docs, "mine.zip"), "");
  await assert.rejects(b.create(null, {}), /mine\.zip already exists/);
  assert.equal(calls.length, 1);
});

test("restore: only the file that was chosen and could be read", async () => {
  const { b, calls } = setup({ open: "/media/usb/b.zip", answer: { status: 200, body: { books: 3 } } });
  await assert.rejects(b.restore("/home/me/Books"), /Choose a backup first/);
  assert.deepEqual(await b.choose(null), { name: "b.zip", books: 3 });
  await b.restore("/home/me/Books");
  await b.restore({ evil: 1 });
  assert.deepEqual(calls, [
    ["/api/backup/inspect", { path: "/media/usb/b.zip" }],
    ["/api/backup/restore", { path: "/media/usb/b.zip", library_folder: "/home/me/Books" }],
    ["/api/backup/restore", { path: "/media/usb/b.zip", library_folder: null }],
  ]);

  const bad = setup({ open: "/x.zip", answer: { status: 400, body: { detail: "This file is damaged." } } });
  await assert.rejects(bad.b.choose(null), /This file is damaged\./);
  await assert.rejects(bad.b.restore(null), /Choose a backup first/);
});

test("cleanSettings: strings only, limited in number and size", () => {
  assert.deepEqual(cleanSettings(null), {});
  assert.deepEqual(cleanSettings({ a: "x", b: {}, c: "y".repeat(100001) }), { a: "x" });
  assert.equal(Object.keys(cleanSettings(Object.fromEntries(Array.from({ length: 80 }, (_, i) => [`k${i}`, "v"])))).length, 50);
});
