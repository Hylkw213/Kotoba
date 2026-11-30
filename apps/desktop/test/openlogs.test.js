"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { openLogFolder } = require("../src/openlogs");

const base = { appUrl: "kotoba://app", logDir: "/logs", isAppUrl: (u) => u.startsWith("kotoba://app") };

test("opens the log dir for the app window and ignores any renderer path", async () => {
  const opened = [];
  const r = await openLogFolder({ ...base, senderUrl: "kotoba://app/queue", openPath: async (p) => (opened.push(p), "") });
  assert.equal(r, "");
  assert.deepEqual(opened, ["/logs"]);
});

test("refuses other origins", async () => {
  let called = false;
  const r = await openLogFolder({ ...base, senderUrl: "https://evil.example", openPath: async () => ((called = true), "") });
  assert.equal(r, "not allowed");
  assert.equal(called, false);
});

test("passes through openPath's error text", async () => {
  const r = await openLogFolder({ ...base, senderUrl: "kotoba://app/", openPath: async () => "no such file manager" });
  assert.equal(r, "no such file manager");
});
