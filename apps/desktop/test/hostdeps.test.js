"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { missing, missingReport, installCommand, parseOsRelease } = require("../src/hostdeps");

function fakeHost({ present = ["ffmpeg", "espeak-ng", "tesseract"], langs = "List of available languages (2):\neng\nosd\n", code = 0 } = {}) {
  const runs = [];
  return {
    which: async (n) => (present.includes(n) ? `/usr/bin/${n}` : null),
    run: async (cmd, args) => {
      runs.push([cmd, ...args]);
      return { code, out: langs };
    },
    runs,
  };
}

test("hostdeps: everything present -> nothing missing", async () => {
  assert.deepEqual(await missing(fakeHost()), []);
});

test("hostdeps: reports each missing program in a stable order", async () => {
  assert.deepEqual(await missing(fakeHost({ present: ["espeak-ng"] })), ["ffmpeg", "tesseract"]);
});

test("hostdeps: missing tesseract skips the language check", async () => {
  const h = fakeHost({ present: ["ffmpeg", "espeak-ng"] });
  await missing(h);
  assert.equal(h.runs.length, 0);
});

test("hostdeps: tesseract without English data -> tesseract-eng", async () => {
  assert.deepEqual(await missing(fakeHost({ langs: "List of available languages (1):\nosd\n" })), ["tesseract-eng"]);
});

test("hostdeps: tesseract --list-langs failing counts as no English data", async () => {
  assert.deepEqual(await missing(fakeHost({ code: 1 })), ["tesseract-eng"]);
});

test("hostdeps: per-distro install commands use that distro's package names", () => {
  const arch = parseOsRelease('NAME="Arch Linux"\nID=arch\n');
  const ubuntu = parseOsRelease("ID=ubuntu\nID_LIKE=debian\n");
  const fedora = parseOsRelease('ID=fedora\n');
  assert.equal(installCommand(["ffmpeg", "tesseract-eng"], arch), "sudo pacman -S --needed ffmpeg tesseract-data-eng");
  assert.equal(installCommand(["espeak-ng"], ubuntu), "sudo apt install -y espeak-ng");
  assert.equal(installCommand(["ffmpeg"], fedora), "sudo dnf install -y ffmpeg-free");
});

test("hostdeps: a missing tesseract also installs its English data", () => {
  assert.equal(
    installCommand(["tesseract"], { ID: "debian" }),
    "sudo apt install -y tesseract-ocr tesseract-ocr-eng",
  );
});

test("hostdeps: one missing program is named, with what it's for", () => {
  const r = missingReport(["espeak-ng"], { platform: "linux", osRelease: { ID: "arch" } });
  assert.equal(r.text, "Kotoba needs espeak-ng");
  assert.equal(r.command, "sudo pacman -S --needed espeak-ng");
  assert.match(r.detail, /^It works out how unusual words are pronounced\. Install it with the command below/);
});

test("hostdeps: several missing programs are all named and listed", () => {
  const r = missingReport(["ffmpeg", "espeak-ng", "tesseract"], { platform: "win32" });
  assert.equal(r.text, "Kotoba needs ffmpeg, espeak-ng and tesseract");
  assert.deepEqual(r.programs.map((p) => p.name), ["ffmpeg", "espeak-ng", "tesseract"]);
  assert.ok(r.programs.every((p) => p.use));
  assert.match(r.command, /^winget install/);
});

test("hostdeps: unknown distro gets words instead of a command, not a dead end", () => {
  assert.equal(installCommand(["ffmpeg"], {}), null);
  const r = missingReport(["ffmpeg", "tesseract"], { platform: "linux" });
  assert.equal(r.command, undefined);
  assert.equal(r.text, "Kotoba needs ffmpeg and tesseract");
  assert.match(r.detail, /package manager \(tesseract also needs its English language data\)/);
});
