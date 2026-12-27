"use strict";

// The control socket of the always-on server proof of concept (issue #166).

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");

const { createControl, createSettings, setLibraryFolder, stillChanging, syncLibrary } = require("../scripts/phone-server");

test("control socket: sets the password, lists phones, signs out", async (t) => {
  const revoked = [];
  let password = null;
  const phone = {
    password: {
      isSet: () => password !== null,
      set: async (p) => {
        if (p.length < 8) throw new Error("too short");
        password = p;
      },
    },
    listDevices: () => [{ id: "ab12" }],
    revokeDevice: (id) => (revoked.push(id), id === "ab12"),
  };
  const socketPath = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-control-")), "c.sock");
  const control = createControl(phone);
  await new Promise((r) => control.listen(socketPath, r));
  t.after(() => control.close());
  const call = (method, url, body) =>
    new Promise((resolve, reject) => {
      const req = http.request({ socketPath, method, path: url, agent: false }, (res) => {
        let data = "";
        res.on("data", (c) => (data += c));
        res.on("end", () => resolve({ status: res.statusCode, body: JSON.parse(data) }));
      });
      req.on("error", reject);
      req.end(body);
    });

  assert.deepEqual((await call("GET", "/password")).body, { set: false, code: null });
  assert.deepEqual(await call("POST", "/password", "short"), { status: 500, body: { error: "too short" } });
  assert.equal((await call("POST", "/password", "pässwörd 1")).status, 200);
  assert.equal(password, "pässwörd 1");
  assert.deepEqual((await call("GET", "/password")).body, { set: true, code: null });

  assert.deepEqual((await call("GET", "/phones")).body, [{ id: "ab12" }]);
  assert.deepEqual((await call("DELETE", "/phones/ab12")).body, { removed: true });
  assert.deepEqual((await call("DELETE", "/phones/ff")).body, { removed: false });
  assert.equal((await call("DELETE", "/phones/../x")).status, 404);
  assert.deepEqual(revoked, ["ab12", "ff"]);
});

test("a new server gets a library folder, once", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-folder-"));
  const settings = createSettings(path.join(dir, "web"));
  const folder = path.join(dir, "home", "Books");
  let saved = null;
  let up = false;
  const call = async (method, _route, json) => {
    if (!up) throw new Error("ECONNREFUSED");
    if (method === "PUT") saved = json.library_folder_path;
    return { status: 200, body: { library_folder_path: saved } };
  };
  assert.equal(await setLibraryFolder({ settings, call, folder }), false);
  up = true;
  assert.equal(await setLibraryFolder({ settings, call, folder }), true);
  assert.equal(saved, folder);
  assert.ok(fs.existsSync(folder));
  saved = null; // cleared in Settings: stays that way
  assert.equal(await setLibraryFolder({ settings, call, folder }), true);
  assert.equal(saved, null);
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
