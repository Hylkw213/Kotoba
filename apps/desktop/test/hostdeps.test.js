"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { missing, installCommand, parseOsRelease } = require("../src/hostdeps");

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

test("hostdeps: unknown distro gets plain names, not a dead end", () => {
  assert.match(installCommand(["ffmpeg", "tesseract-eng"], {}), /ffmpeg, tesseract English language data/);
});
