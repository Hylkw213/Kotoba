"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const { explainStartFailure, forcedDowngradeEnv } = require("../src/startfailure");

// The last line of the api's traceback (apps/api/app/db.py NewerLibraryError).
const LOG =
  "[api] Traceback (most recent call last):\n" +
  "[api] app.db.NewerLibraryError: this library was written by a newer Kotoba (library format 48; this version knows up to 46)\n";

test("a newer library gets a plain explanation with both formats", () => {
  const r = explainStartFailure(LOG);
  assert.equal(r.title, "This library is from a newer Kotoba");
  assert.match(r.advice, /library format 48; this version knows up to 46/);
  assert.match(r.advice, /Install the newer version/);
});

test("any other failure is left to the generic message", () => {
  assert.equal(explainStartFailure("[api] OSError: address already in use"), null);
  assert.equal(explainStartFailure(""), null);
  assert.equal(explainStartFailure(undefined), null);
});

test("the force flag is only passed for an explicit allowNewerLibrary: true", () => {
  assert.deepEqual(forcedDowngradeEnv({ allowNewerLibrary: true }), { KOTOBA_ALLOW_NEWER_SCHEMA: "1" });
  for (const s of [{}, { allowNewerLibrary: "true" }, { allowNewerLibrary: 1 }, null, undefined]) {
    assert.deepEqual(forcedDowngradeEnv(s), {});
  }
});
