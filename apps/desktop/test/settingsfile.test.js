"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { readSettingsFile, writeSettingsFile } = require("../src/settingsfile");

function dir(t) {
  const d = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-settings-"));
  t.after(() => fs.rmSync(d, { recursive: true, force: true }));
  return d;
}

test("anything but an object reads as no settings", (t) => {
  const file = path.join(dir(t), "settings.json");
  assert.deepEqual(readSettingsFile(file), {});
  for (const text of ["", "null", "[]", '"x"', "7", '{"theme'] ) {
    fs.writeFileSync(file, text);
    assert.deepEqual(readSettingsFile(file), {}, text);
  }
});

test("a failed save keeps the settings there were", (t) => {
  const d = dir(t);
  const file = path.join(d, "new", "settings.json");
  writeSettingsFile(file, { theme: "dark" });
  // A full disk: part of it is written, then the error.
  const full = { ...fs, writeFileSync: (f, s) => { fs.writeFileSync(f, String(s).slice(0, 3)); throw new Error("ENOSPC"); } };
  assert.throws(() => writeSettingsFile(file, { theme: "light" }, /** @type {any} */ (full)), /ENOSPC/);
  assert.deepEqual(readSettingsFile(file), { theme: "dark" });
  assert.deepEqual(fs.readdirSync(path.dirname(file)), ["settings.json"]);
});

test("a symlinked settings.json stays a symlink", { skip: process.platform === "win32" }, (t) => {
  const d = dir(t);
  const real = path.join(d, "dotfiles.json");
  const file = path.join(d, "settings.json");
  fs.writeFileSync(real, "{}");
  fs.symlinkSync(real, file);
  writeSettingsFile(file, { theme: "dark" });
  assert.ok(fs.lstatSync(file).isSymbolicLink());
  assert.deepEqual(readSettingsFile(real), { theme: "dark" });
});
