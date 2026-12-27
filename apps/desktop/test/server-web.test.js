"use strict";

// The web interface of an always-on server (issue #166): who gets in, and
// what a signed-in browser may reach.

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");

const { createDevices } = require("../src/phone/devices");
const { createPassword } = require("../src/phone/password");
const { browserName, createWeb } = require("../src/server/web");

const DAY_MS = 24 * 3600 * 1000;

async function setup(t, options = {}) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-web-"));
  const distDir = path.join(dir, "dist");
  fs.mkdirSync(distDir);
  fs.writeFileSync(path.join(distDir, "index.html"), "<html><head></head><body></body></html>");
  const seen = [];
  const api = http.createServer((req, res) => {
    seen.push({ method: req.method, url: req.url, headers: req.headers });
    if (req.url === "/api/events") return res.writeHead(200, { "content-type": "text/event-stream" }), res.write(": hi\n\n");
    let size = 0;
    req.on("data", (c) => (size += c.length));
    req.on("end", () => res.writeHead(200, { "content-type": "application/json" }).end(JSON.stringify({ size })));
  });
  await new Promise((r) => api.listen(0, "127.0.0.1", r));
  const events = [];
  const clock = { now: Date.now() };
  const now = () => clock.now;
  const password = createPassword({ phoneDir: path.join(dir, "phone") });
  const web = createWeb({
    password,
    sessions: createDevices({ phoneDir: path.join(dir, "web"), now }),
    distDir,
    apiSocket: { host: "127.0.0.1", port: api.address().port },
    name: 'Shelf "1"',
    emit: (e) => events.push(e),
    now,
    ...options,
  });
  await web.start({ port: 0, host: "127.0.0.1" });
  t.after(() => (web.stop(), api.close(), api.closeAllConnections()));
  const port = web.server.address().port;
  const call = (method, url, { body, cookie, headers } = {}) =>
    new Promise((resolve, reject) => {
      const req = http.request({ host: "127.0.0.1", port, method, path: url, agent: false, headers: { ...(cookie ? { cookie } : {}), ...headers } }, (res) => {
        let data = "";
        res.on("data", (c) => (data += c));
        res.on("error", () => resolve({ status: res.statusCode, cut: true }));
        res.on("end", () => resolve({ status: res.statusCode, headers: res.headers, data, cookie: res.headers["set-cookie"]?.[0].split(";")[0] }));
        if (url === "/api/events") resolve({ status: res.statusCode, res });
      });
      req.on("error", reject);
      req.end(typeof body === "object" ? JSON.stringify(body) : body);
    });
  return { web, password, events, seen, call, clock, port };
}

test("first visit: only the code from the log sets the password", async (t) => {
  const { call, events, password } = await setup(t);
  assert.match((await call("GET", "/")).data, /name="kotoba-server" content="setup" data-name="Shelf &quot;1&quot;"/);
  const { code } = events[0];
  assert.equal((await call("POST", "/server/setup", { body: { code: "AAAA-AAAA", password: "correct horse" } })).status, 401);
  assert.equal(password.isSet(), false);
  const short = await call("POST", "/server/setup", { body: { code, password: "short" } });
  assert.deepEqual([short.status, JSON.parse(short.data).detail], [400, "The password needs at least 8 characters."]);
  const done = await call("POST", "/server/setup", { body: { code: code.toLowerCase().replace("-", " "), password: "correct horse" } });
  assert.equal(done.status, 200);
  assert.match((await call("GET", "/", { cookie: done.cookie })).data, /content="app"/);
  assert.match((await call("GET", "/")).data, /content="signin"/);
  assert.equal((await call("POST", "/server/setup", { body: { code, password: "another one" } })).status, 409);
});

test("guessing the code gets a new code", async (t) => {
  const { call, events } = await setup(t);
  for (let i = 0; i < 10; i++) await call("POST", "/server/setup", { body: { code: "x", password: "correct horse" } });
  assert.equal(events.length, 2);
  assert.notEqual(events[0].code, events[1].code);
  assert.equal((await call("POST", "/server/setup", { body: { code: events[0].code, password: "correct horse" } })).status, 401);
});

test("signed in: the api without its dangerous routes, and never for another website", async (t) => {
  const { call, password, seen, port } = await setup(t);
  await password.set("correct horse");
  assert.equal((await call("GET", "/api/docs")).status, 401);
  assert.equal((await call("POST", "/server/signin", { body: { password: "nope nope" } })).status, 401);
  const { cookie, headers } = await call("POST", "/server/signin", { body: { password: "correct horse" } });
  assert.match(headers["set-cookie"][0], /HttpOnly; SameSite=Lax/);
  assert.equal((await call("GET", "/api/docs", { cookie: `${cookie}x` })).status, 401);
  assert.deepEqual(seen, []);

  const upload = await call("POST", "/api/docs?x=1", { cookie, body: "12345", headers: { origin: `http://127.0.0.1:${port}` } });
  assert.deepEqual([upload.status, upload.data], [200, '{"size":5}']);
  assert.deepEqual([seen[0].url, seen[0].headers.host, seen[0].headers.cookie, seen[0].headers.origin], ["/api/docs?x=1", "kotoba", undefined, undefined]);

  for (const url of ["/api/backup/restore", "/api/%62ackup/create", "/api/shutdown", "/api/%73hutdown"]) assert.equal((await call("POST", url, { cookie })).status, 403, url);
  for (const headers of [{ origin: "http://evil.example" }, { origin: "http://127.0.0.1:1" }, { origin: "null" }, { "sec-fetch-site": "cross-site" }]) {
    assert.equal((await call("POST", "/api/docs", { cookie, headers })).status, 403, JSON.stringify(headers));
  }
  assert.equal(seen.length, 1);
});

test("signing out ends the event stream, and another password the other browsers", async (t) => {
  const { call, password, clock } = await setup(t);
  await password.set("correct horse");
  const signIn = async () => (await call("POST", "/server/signin", { body: { password: "correct horse" } })).cookie;
  const [a, b] = [await signIn(), await signIn()];
  const { res } = await call("GET", "/api/events", { cookie: b });
  const ended = new Promise((r) => res.on("close", r));
  assert.equal((await call("POST", "/server/password", { cookie: a, body: { current: "wrong", password: "battery staple" } })).status, 403);
  assert.equal((await call("POST", "/server/password", { cookie: a, body: { current: "correct horse", password: "battery staple" } })).status, 200);
  await ended;
  assert.equal((await call("GET", "/server/browsers", { cookie: b })).status, 401);
  const [only] = JSON.parse((await call("GET", "/server/browsers", { cookie: a })).data);
  assert.equal(only.current, true);
  clock.now += 80 * DAY_MS;
  assert.equal((await call("GET", "/server/browsers", { cookie: a })).status, 200); // used, so it stays
  clock.now += 91 * DAY_MS;
  assert.equal((await call("GET", "/server/browsers", { cookie: a })).status, 401);

  const c = (await call("POST", "/server/signin", { body: { password: "battery staple" } })).cookie;
  assert.equal((await call("POST", "/server/signout", { cookie: c })).status, 200);
  assert.equal((await call("GET", "/server/browsers", { cookie: c })).status, 401);
});

test("behind a reverse proxy: its https address, and each visitor's own limit", async (t) => {
  const { call, password } = await setup(t, { publicUrl: "https://kotoba.example" });
  await password.set("correct horse");
  const from = (ip, given) => call("POST", "/server/signin", { body: { password: given }, headers: { origin: "https://kotoba.example", host: "kotoba.example", "x-forwarded-for": ip } });
  for (let i = 0; i < 10; i++) await from("10.0.0.9", "wrong");
  assert.equal((await from("10.0.0.9", "correct horse")).status, 429);
  const ok = await from("10.0.0.8", "correct horse");
  assert.equal(ok.status, 200);
  assert.match(ok.headers["set-cookie"][0], /; Secure/);
});

test("browsers are told apart by name", () => {
  assert.equal(browserName("Mozilla/5.0 (X11; Linux x86_64; rv:140.0) Gecko/20100101 Firefox/140.0"), "Firefox on Linux");
  assert.equal(browserName("Mozilla/5.0 (Windows NT 10.0) AppleWebKit/537.36 Chrome/130.0 Safari/537.36 Edg/130.0"), "Edge on Windows");
  assert.equal(browserName(undefined), "Browser");
});
