"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { createLaterSetup } = require("../src/latersetup");

const explain = (err) => ({ text: err.message, advice: "advice", details: "details", kind: err.message === "offline" ? "network" : "other" });
const soon = () => new Promise((r) => setTimeout(r, 10));

test("later setup: says how far it is, and then uses it", async () => {
  const seen = [];
  const setup = createLaterSetup({
    install: async ({ onProgress }) => onProgress({ fraction: 0.5, text: "Downloading…", detail: "" }),
    done: () => void seen.push("used"),
    explain,
    onStatus: (s) => seen.push(s.phase),
  });
  await setup.start();
  assert.deepEqual(seen, ["progress", "used", "ready"]);
});

test("later setup: tries again by itself when it was the connection, not for a full disk", async () => {
  for (const [message, tries] of [["offline", 2], ["disk full", 1]]) {
    let n = 0;
    const seen = [];
    const setup = createLaterSetup({
      install: async () => {
        if (++n === 1) throw new Error(message);
      },
      done: () => {},
      explain,
      onStatus: (s) => seen.push(s),
      retryMs: 1,
    });
    await setup.start();
    assert.deepEqual(seen[0], { phase: "error", text: message, advice: "advice", details: "details", retrying: tries === 2 });
    await soon();
    assert.equal(n, tries);
    await setup.start(); // "Try again"
    assert.equal(seen.at(-1).phase, "ready");
    await setup.stop();
  }
});

test("later setup: one at a time, and nothing is said or done after stop", async () => {
  let n = 0;
  const seen = [];
  const setup = createLaterSetup({
    install: ({ signal, onProgress }) => {
      n++;
      return new Promise((resolve) => signal.addEventListener("abort", () => {
        onProgress({ fraction: 1, text: "", detail: "" });
        resolve();
      }));
    },
    done: () => void seen.push("used"),
    explain,
    onStatus: (s) => seen.push(s),
  });
  void setup.start();
  void setup.start();
  await setup.stop();
  void setup.start();
  assert.equal(n, 1);
  assert.deepEqual(seen, []);
});
