"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { makeBooksFolder } = require("../src/booksfolder");

test("books folder: made once, used again, and never in the way of something else", () => {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-books-"));
  const dir = path.join(home, "Kotoba Books");
  assert.equal(makeBooksFolder(home), dir);
  fs.writeFileSync(path.join(dir, "a.epub"), "");
  assert.equal(makeBooksFolder(home), dir);
  assert.deepEqual(fs.readdirSync(dir), ["a.epub"]);
  fs.rmSync(dir, { recursive: true });
  fs.writeFileSync(dir, "a file");
  fs.symlinkSync(path.join(home, "gone"), `${dir} 2`);
  assert.equal(makeBooksFolder(home), `${dir} 3`);
  assert.throws(() => makeBooksFolder(path.join(home, "no such home")));
});
