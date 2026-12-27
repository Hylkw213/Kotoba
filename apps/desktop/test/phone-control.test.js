"use strict";

// The control socket of the always-on server proof of concept (issue #166).

const test = require("node:test");
const assert = require("node:assert/strict");
const { EventEmitter } = require("node:events");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");

const { createControl, stillChanging, syncLibrary } = require("../scripts/phone-server");

test("control socket: pairs only when asked, reports the phone, unpairs", async (t) => {
  const phone = new EventEmitter();
  let active = false;
  const revoked = [];
  Object.assign(phone, {
    pairing: { isActive: () => active },
    createPairing: async () => ((active = true), { uri: "kotoba-pair:?x", expiresAt: 5, qrDataUrl: "big" }),
    cancelPairing: () => (active = false),
    listDevices: () => [{ id: "ab12" }],
    revokeDevice: (id) => (revoked.push(id), id === "ab12"),
  });
  const socketPath = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-control-")), "c.sock");
  const control = createControl(phone);
  await new Promise((r) => control.listen(socketPath, r));
  t.after(() => control.close());
  const call = (method, url) =>
    new Promise((resolve, reject) => {
      const req = http.request({ socketPath, method, path: url, agent: false }, (res) => {
        let data = "";
        res.on("data", (c) => (data += c));
        res.on("end", () => resolve({ status: res.statusCode, body: JSON.parse(data) }));
      });
      req.on("error", reject);
      req.end();
    });

  assert.deepEqual((await call("GET", "/pair")).body, { active: false, paired: null });
  assert.deepEqual((await call("POST", "/pair")).body, { uri: "kotoba-pair:?x", expiresAt: 5 });
  assert.equal((await call("GET", "/pair")).body.active, true);
  phone.emit("status", { type: "paired", device: { id: "ab12", name: "Pixel" } });
  assert.deepEqual((await call("GET", "/pair")).body.paired, { id: "ab12", name: "Pixel" });
  await call("POST", "/pair");
  assert.equal((await call("GET", "/pair")).body.paired, null, "a new code forgets the last phone");
  await call("DELETE", "/pair");
  assert.equal(active, false);
  assert.deepEqual((await call("DELETE", "/phones/ab12")).body, { removed: true });
  assert.deepEqual((await call("DELETE", "/phones/ff")).body, { removed: false });
  assert.equal((await call("DELETE", "/phones/../x")).status, 404);
  assert.deepEqual(revoked, ["ab12", "ff"]);

  phone.createPairing = async () => {
    throw new Error("nope");
  };
  assert.deepEqual(await call("POST", "/pair"), { status: 500, body: { error: "nope" } });
});

test("library sync: asks the api, and survives one that is down", async (t) => {
  const seen = [];
  const api = http.createServer((req, res) => {
    seen.push([req.method, req.url, req.headers.host, req.headers.authorization]);
    res.end("{}");
  });
  await new Promise((r) => api.listen(0, "127.0.0.1", r));
  t.after(() => api.close());
  const port = api.address().port;
  assert.equal(await syncLibrary({ port, token: "t0k" }), 200);
  assert.deepEqual(seen, [["POST", "/api/library/sync", "kotoba", "Bearer t0k"]]);
  api.closeAllConnections();
  await new Promise((r) => api.close(r));
  assert.equal(await syncLibrary({ port }), null);
});

test("a book that is still being copied holds the library sync back", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-books-"));
  assert.equal(await stillChanging(path.join(dir, "missing")), false);
  assert.equal(await stillChanging(dir), false);
  fs.mkdirSync(path.join(dir, "Author"));
  fs.writeFileSync(path.join(dir, "Author", "book.epub"), "half");
  assert.equal(await stillChanging(dir), true);
  assert.equal(await stillChanging(dir, 60000, Date.now() + 61000), false);
});
