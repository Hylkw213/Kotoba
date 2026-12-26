"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { openLibraryFolder } = require("../src/openlibrary");

function setup({ folder = "/home/u/Books", isDirectory = async () => true, senderUrl = "kotoba://app/", problem = "" } = {}) {
  const opened = [];
  const run = () =>
    openLibraryFolder({
      senderUrl,
      appUrl: "kotoba://app",
      isAppUrl: (u) => u.startsWith("kotoba://app"),
      getSettings: async () => ({ status: 200, body: { library_folder_path: folder } }),
      isDirectory,
      openPath: async (p) => (opened.push(p), problem),
      homeDir: "/home/u",
    });
  return { opened, run };
}

test("opens the saved folder", async () => {
  const { opened, run } = setup();
  assert.equal(await run(), "");
  assert.deepEqual(opened, ["/home/u/Books"]);
});

test("~ is the home folder", async () => {
  const { opened, run } = setup({ folder: "~/Books" });
  await run();
  assert.deepEqual(opened, [path.join("/home/u", "Books")]);
});

test("opens nothing for another page, without a folder, or for a file", async () => {
  for (const options of [{ senderUrl: "https://evil.example" }, { folder: null }, { isDirectory: async () => false }]) {
    const { opened, run } = setup(options);
    assert.notEqual(await run(), "");
    assert.deepEqual(opened, []);
  }
});

test("passes on why it couldn't be opened", async () => {
  assert.equal(await setup({ problem: "no file manager" }).run(), "no file manager");
});
