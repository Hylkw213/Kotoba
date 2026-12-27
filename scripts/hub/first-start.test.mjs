// node --test scripts/hub/
import test from "node:test";
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn } from "node:child_process";
import { fileURLToPath } from "node:url";
import { FAULTS } from "./first-start.mjs";

const HERE = path.dirname(fileURLToPath(import.meta.url));

/** Plays setup in `dir` with one line on stdin; returns the statuses. */
async function play(dir, line) {
  const child = spawn(process.execPath, [path.join(HERE, "first-start-setup.mjs"), path.join(HERE, "../.."), dir]);
  child.stdin.write(`${line}\n`);
  let out = "";
  child.stdout.on("data", (d) => { out += d; });
  await new Promise((resolve) => child.on("close", resolve));
  return out.trim().split("\n").map((l) => JSON.parse(l));
}

test("first start: this checkout's setup runs to the end, fails in words, and picks up where it stopped", async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-first-start-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));

  const titles = [];
  for (const fault of FAULTS) {
    const last = (await play(dir, fault)).at(-1);
    assert.equal(last.phase, "error");
    assert.ok(last.advice && last.details);
    titles.push(last.text);
  }
  assert.equal(new Set(titles).size, FAULTS.length, `each its own screen: ${titles}`);

  // Those failed before the first download; now with one, as after closing halfway.
  fs.mkdirSync(path.join(dir, "cache"), { recursive: true });
  fs.writeFileSync(path.join(dir, "cache/downloaded.json"), '["numpy"]');
  const seen = await play(dir, "skip");
  assert.deepEqual(seen.at(-1), { done: true });
  assert.ok(seen.some((s) => s.resumed), "goes on where it stopped");
  const bar = seen.filter((s) => s.phase === "progress").map((s) => s.fraction);
  assert.deepEqual(bar, [...bar].sort((a, b) => a - b));
});
