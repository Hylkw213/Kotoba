"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const sec = require("../src/security");
const { processSpecs } = require("../src/procs");

test("isSafeExternalUrl allows only http(s)", () => {
  assert.equal(sec.isSafeExternalUrl("https://example.com/x"), true);
  assert.equal(sec.isSafeExternalUrl("http://example.com"), true);
  for (const u of ["file:///etc/passwd", "javascript:alert(1)", "smb://host/share", "ms-msdt:foo", "not a url", ""]) {
    assert.equal(sec.isSafeExternalUrl(u), false, u);
  }
});

test("isOwnNavigation allows the app and the splash file only", () => {
  const splash = sec.splashFileUrl(path.join("/opt/kotoba", "splash.html"));
  const o = { appUrl: "http://127.0.0.1:8000", splashFileUrl: splash };
  assert.equal(sec.isOwnNavigation("http://127.0.0.1:8000", o), true);
  assert.equal(sec.isOwnNavigation("http://127.0.0.1:8000/library", o), true);
  assert.equal(sec.isOwnNavigation(splash, o), true);
  assert.equal(sec.isOwnNavigation("http://127.0.0.1:8000.evil.com/", o), false);
  assert.equal(sec.isOwnNavigation("file:///etc/passwd", o), false);
  assert.equal(sec.isOwnNavigation("https://example.com", o), false);
});

test("newToken is 64 hex chars and differs per call", () => {
  const a = sec.newToken();
  assert.match(a, /^[0-9a-f]{64}$/);
  assert.notEqual(a, sec.newToken());
});

test("authHeaderListener adds the bearer header and keeps others", () => {
  let out;
  sec.authHeaderListener("tok")({ requestHeaders: { Range: "bytes=0-" } }, (r) => (out = r));
  assert.deepEqual(out.requestHeaders, { Range: "bytes=0-", Authorization: "Bearer tok" });
});

test("processSpecs passes the token to both processes", () => {
  const [engine, api] = processSpecs({ python: "/py", pythonPath: "/s", flavor: "cpu", dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h", token: "abc" });
  assert.equal(engine.env.ENGINE_TOKEN, "abc");
  assert.equal(api.env.ENGINE_TOKEN, "abc");
  assert.equal(api.env.KOTOBA_API_TOKEN, "abc");
  assert.equal(engine.env.KOTOBA_API_TOKEN, undefined);
});
