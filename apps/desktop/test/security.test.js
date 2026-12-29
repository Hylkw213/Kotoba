"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const sec = require("../src/security");
const { processSpecs, engineSpec } = require("../src/procs");

test("isSafeExternalUrl allows only http(s)", () => {
  assert.equal(sec.isSafeExternalUrl("https://example.com/x"), true);
  assert.equal(sec.isSafeExternalUrl("http://example.com"), true);
  for (const u of ["file:///etc/passwd", "javascript:alert(1)", "smb://host/share", "ms-msdt:foo", "not a url", ""]) {
    assert.equal(sec.isSafeExternalUrl(u), false, u);
  }
});

test("isOwnNavigation allows the app and the splash file only", () => {
  const splash = sec.splashFileUrl(path.join("/opt/kotoba", "splash.html"));
  const o = { appUrl: "kotoba://app", splashFileUrl: splash };
  assert.equal(sec.isOwnNavigation("kotoba://app", o), true);
  assert.equal(sec.isOwnNavigation("kotoba://app/library", o), true);
  assert.equal(sec.isOwnNavigation(splash, o), true);
  assert.equal(sec.isOwnNavigation("kotoba://application/", o), false);
  assert.equal(sec.isOwnNavigation("http://127.0.0.1:8000/", o), false);
  assert.equal(sec.isOwnNavigation("file:///etc/passwd", o), false);
  assert.equal(sec.isOwnNavigation("https://example.com", o), false);
});

test("newToken is 64 hex chars and differs per call", () => {
  const a = sec.newToken();
  assert.match(a, /^[0-9a-f]{64}$/);
  assert.notEqual(a, sec.newToken());
});

test("isAllowedRendererRequest: own scheme, blob/data and devtools only", () => {
  for (const u of ["kotoba://app", "kotoba://app/", "kotoba://app/api/health", "blob:kotoba://app/1234", "data:text/plain,hi", "devtools://devtools/bundled/x.js"]) {
    assert.equal(sec.isAllowedRendererRequest(u), true, u);
  }
  for (const u of ["http://127.0.0.1:8000/api/health", "https://example.com/", "kotoba://application/x", "kotoba://app.evil/x", "file:///etc/passwd", "ws://127.0.0.1:8000/"]) {
    assert.equal(sec.isAllowedRendererRequest(u), false, u);
  }
});

test("processSpecs passes the token to both processes", () => {
  const o = { python: "/py", apiSock: "/r/api.sock", engineSock: "/r/engine.sock", pythonPath: "/s", flavor: "cpu", dataDir: "/d", modelsDir: "/m", staticDir: "/s", homeDir: "/h", token: "abc" };
  const [api] = processSpecs(o);
  const engine = engineSpec({ ...o, sock: o.engineSock });
  assert.equal(engine.env.ENGINE_TOKEN, "abc");
  assert.equal(api.env.ENGINE_TOKEN, "abc");
  assert.equal(api.env.KOTOBA_API_TOKEN, "abc");
  assert.equal(engine.env.KOTOBA_API_TOKEN, undefined);
});

test("isAppUrl compares scheme and host", () => {
  assert.equal(sec.isAppUrl("kotoba://app/"), true);
  assert.equal(sec.isAppUrl("kotoba://app/#/doc/1"), true);
  assert.equal(sec.isAppUrl("kotoba://evil/"), false);
  assert.equal(sec.isAppUrl("http://app/"), false);
  assert.equal(sec.isAppUrl("garbage"), false);
});

test("isAllowedRendererRequest: the dev server origin is allowed only when passed", () => {
  const dev = { devServer: "http://127.0.0.1:5173" };
  for (const u of ["http://127.0.0.1:5173/@vite/client", "ws://127.0.0.1:5173/?token=x", "http://127.0.0.1:5173/"]) {
    assert.equal(sec.isAllowedRendererRequest(u, "kotoba://app", dev), true, u);
    assert.equal(sec.isAllowedRendererRequest(u), false, u);
  }
  for (const u of ["http://127.0.0.1:5174/", "ws://127.0.0.1:5174/", "https://127.0.0.1:5173/", "http://localhost:5173/", "file:///etc/passwd"]) {
    assert.equal(sec.isAllowedRendererRequest(u, "kotoba://app", dev), false, u);
  }
  assert.equal(sec.isAllowedRendererRequest("kotoba://app/x", "kotoba://app", dev), true);
});
