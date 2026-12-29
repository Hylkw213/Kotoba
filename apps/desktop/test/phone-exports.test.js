"use strict";

// The phone transport v2: the desktop dials out. A "fake phone" here is a
// plain net.createServer on 127.0.0.1 that, on accept, runs tls.connect over
// the accepted socket (pinning the desktop fingerprint) and then speaks HTTP
// over it, the way the real app's HttpClient does.

const test = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const net = require("node:net");
const os = require("node:os");
const path = require("node:path");
const tls = require("node:tls");

const { PhoneService } = require("../src/phone");

const TOKEN = "api-token-123";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
async function until(fn, ms = 5000, what = "condition") {
  const t0 = Date.now();
  for (;;) {
    const v = await fn();
    if (v) return v;
    if (Date.now() - t0 > ms) throw new Error(`timed out waiting for ${what}`);
    await sleep(10);
  }
}

// Fake api on a unix socket; records every request it sees.
async function fakeApi() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-phone-api-"));
  const sock = path.join(dir, "api.sock");
  const seen = [];
  const state = { e3: { status: "running", progress: 10, message: "Encoding" } };
  const exportsOf = { d1: [{ job_id: "e1", status: "done", format: "m4b", size_bytes: 4242 }, { job_id: "e2", status: "running", format: "mp3", size_bytes: null }] };
  const json = (res, status, body) => {
    res.writeHead(status, { "content-type": "application/json" });
    res.end(JSON.stringify(body));
  };
  const server = http.createServer((req, res) => {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      const body = Buffer.concat(chunks);
      seen.push({ method: req.method, url: req.url, headers: req.headers, body });
      let m;
      if ((m = /^\/api\/jobs\/([^/?]+)$/.exec(req.url))) {
        const id = m[1];
        if (state.deleted && state.deleted.has(id)) return json(res, 404, { detail: "nope" });
        if (state[id]) return json(res, 200, { id, doc_id: "d1", kind: "export", created_at: "x", ...state[id] });
        if (id === "e1" || id === "e2") return json(res, 200, { id, doc_id: "d1", kind: "export", status: id === "e1" ? "done" : "running", created_at: "x" });
        if (id === "synth1") return json(res, 200, { id, doc_id: "d1", kind: "synthesis", status: "done", created_at: "x" });
        return json(res, 404, { detail: "nope" });
      }
      if ((m = /^\/api\/docs\/([^/?]+)$/.exec(req.url)) && state.trashed && state.trashed.has(m[1])) return json(res, 404, { detail: "not found" });
      if (req.url.startsWith("/api/exports?")) return json(res, 200, state.active || []);
      if (req.url === "/api/docs/d1/exports" && req.method === "POST") return json(res, 202, { job_id: "e3", resumed_from: null });
      if (req.url.startsWith("/api/docs/d1/exports")) return json(res, 200, [...exportsOf.d1, { job_id: "e3", status: state.e3.status, format: "mp3", size_bytes: state.e3.status === "done" ? 99 : null, progress_snapshot: { stage: "encoding" } }]);
      if (req.url === "/api/docs/d2") return json(res, 200, { id: "d2", title: "Alice" });
      if (req.url === "/api/docs/d2/exports?partial=true") return json(res, 200, [{ job_id: "e4", status: "done", format: "m4b", size_bytes: 1234, chapters_label: "Chapters 3-4" }]);
      if (req.url === "/api/docs/d2/exports") return json(res, 200, []); // partials hidden without ?partial=true
      if (req.url === "/api/docs/d1") return json(res, 200, { id: "d1", title: "Moby Dick" });
      if (req.url.endsWith("/download")) {
        const data = Buffer.from("0123456789");
        const r = /bytes=(\d+)-(\d+)?/.exec(req.headers.range || "");
        if (r) {
          const start = Number(r[1]);
          const end = r[2] ? Number(r[2]) : data.length - 1;
          res.writeHead(206, { "content-type": "audio/mp4", "content-range": `bytes ${start}-${end}/${data.length}`, "accept-ranges": "bytes" });
          return res.end(data.subarray(start, end + 1));
        }
        res.writeHead(200, { "content-type": "audio/mp4", "accept-ranges": "bytes" });
        return res.end(data);
      }
      res.writeHead(200, { "content-type": "application/json", "set-cookie": "x=1" });
      res.end(JSON.stringify({ ok: true, echoed: body.length }));
    });
  });
  await new Promise((r) => server.listen(sock, r));
  return { sock, seen, server, state, close: () => new Promise((r) => server.close(r)) };
}

// The phone: listens on a test port; TLS client over each accepted socket.
async function fakePhone({ fingerprint, pin = fingerprint, handshake = true } = {}) {
  const idle = []; // pinned, secured, unused sockets
  const all = new Set();
  let accepted = 0;
  const server = net.createServer((raw) => {
    accepted++;
    all.add(raw);
    raw.on("error", () => {});
    raw.on("close", () => all.delete(raw));
    if (!handshake) return; // accepts TCP, never speaks TLS
    const t = tls.connect({ socket: raw, rejectUnauthorized: false, checkServerIdentity: () => undefined });
    t.on("error", () => {});
    t.on("close", () => {
      const i = idle.indexOf(t);
      if (i >= 0) idle.splice(i, 1);
    });
    t.once("secureConnect", () => {
      if (crypto.createHash("sha256").update(t.getPeerCertificate().raw).digest("hex") !== pin) return t.destroy(); // pin mismatch
      // Pooled once the session ticket is read (#208; see phone-server.test.js).
      t.once("session", () => setImmediate(() => idle.push(t)));
    });
  });
  await new Promise((r) => server.listen(0, "127.0.0.1", r));
  const port = server.address().port;

  async function request({ method = "GET", path: p, headers = {}, body, socket } = {}) {
    const t = socket || (await until(() => idle.shift(), 5000, "an idle pooled socket"));
    return new Promise((resolve, reject) => {
      const agent = new http.Agent({ keepAlive: false });
      agent.createConnection = () => t; // the socket is already TLS: the phone never dials
      const req = http.request({ agent, host: "kotoba-desktop", method, path: p, headers }, (res) => {
        const chunks = [];
        res.on("data", (c) => chunks.push(c));
        res.on("end", () => {
          const text = Buffer.concat(chunks).toString();
          let json = null;
          try {
            json = JSON.parse(text);
          } catch {}
          resolve({ status: res.statusCode, headers: res.headers, text, json });
        });
      });
      req.on("error", reject);
      req.end(body);
    });
  }
  return {
    server,
    port,
    idle,
    request,
    accepted: () => accepted,
    open: () => all.size,
    close: async () => {
      for (const s of all) s.destroy();
      for (const t of idle) t.destroy();
      await new Promise((r) => server.close(r));
    },
  };
}

const FAST = { knownMs: 80, pairingSweepMs: 80, netPollMs: 80, unreachableSweepMs: 60000, sweepConnectMs: 400, handshakeMs: 1500, candidateWaitMs: 5000, knownConnectMs: 500 };

function makeService({ dataDir, api, phonePort, hosts = ["127.0.0.1"], interfaces = () => ({}), options = {}, timeouts, desktopName = "testbox" }) {
  return new PhoneService({
    userDataDir: dataDir,
    apiSocket: api.sock,
    apiToken: TOKEN,
    desktopName,
    timeouts,
    exportPollMs: 40,
    dialer: { enumerate: () => hosts, interfaces, options: { ...FAST, ports: [phonePort], ...options } },
  });
}

const authOf = (p) => ({ authorization: `Bearer ${p.device_id}.${p.device_secret}` });

async function setup(t, { phoneOpts, serviceOpts = {} } = {}) {
  const api = await fakeApi();
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-phone-data-"));
  // The identity first (the phone needs the fingerprint to pin).
  const identity = await require("../src/phone/identity").loadOrCreate({ phoneDir: path.join(dataDir, "phone") });
  const phone = await fakePhone({ fingerprint: identity.fingerprint, ...phoneOpts });
  const svc = makeService({ dataDir, api, phonePort: phone.port, ...serviceOpts });
  const events = [];
  svc.on("status", (e) => events.push(e));
  let cleaned = false;
  const cleanup = async () => {
    if (cleaned) return;
    cleaned = true;
    await svc.stop();
    await phone.close();
    await api.close();
  };
  t.after(cleanup);
  async function pair(name = "Pixel") {
    const { uri } = await svc.createPairing();
    const code = new URL(uri.replace("kotoba-pair:", "kotoba-pair://x")).searchParams.get("code");
    const res = await phone.request({ method: "POST", path: "/phone/v1/pair", headers: { "content-type": "application/json" }, body: JSON.stringify({ code, device_name: name }) });
    return { res, code, uri };
  }
  return { api, phone, svc, events, dataDir, identity, pair, cleanup };
}

const J = { "content-type": "application/json" };
async function pairedStart(s) {
  const { res } = await s.pair();
  assert.equal(res.status, 200);
  const auth = authOf(res.json);
  await until(() => s.events.some((e) => e.type === "connected"), 3000, "connected");
  return { id: res.json.device_id, auth };
}
const startExport = (s, auth) => s.phone.request({ method: "POST", path: "/api/docs/d1/exports", headers: { ...auth, ...J, "content-length": "2" }, body: "{}" });
const watchFile = (s) => path.join(s.dataDir, "phone", "watched-exports.json");

test("export via proxy registers a watch; running list shape; done -> inbox once", async (t) => {
  const s = await setup(t);
  const { id, auth } = await pairedStart(s);
  const r = await startExport(s, auth);
  assert.equal(r.status, 202);
  assert.deepEqual(r.json, { job_id: "e3", resumed_from: null }); // body passed through intact
  const saved = JSON.parse(fs.readFileSync(watchFile(s), "utf8"));
  assert.deepEqual(saved.map((w) => [w.deviceId, w.jobId, w.docId]), [[id, "e3", "d1"]]);
  assert.equal(fs.statSync(watchFile(s)).mode & 0o777, 0o600);
  await startExport(s, auth); // same job id again: still one watch
  assert.equal(JSON.parse(fs.readFileSync(watchFile(s), "utf8")).length, 1);

  const running = await until(async () => {
    const x = await s.phone.request({ path: "/phone/v1/exports/running", headers: auth });
    return x.json.exports[0] && x.json.exports[0].title ? x : null;
  }, 3000, "running metadata");
  assert.deepEqual(running.json, { exports: [{ job_id: "e3", doc_id: "d1", title: "Moby Dick", format: "mp3", status: "running", progress: 10, stage: "encoding", message: "Encoding" }] });
  assert.equal((await s.phone.request({ path: "/phone/v1/exports/running" })).status, 401);
  assert.equal(s.svc.inbox.list(id).length, 0);

  s.api.state.e3 = { status: "done", progress: 100, message: null };
  await until(() => s.svc.inbox.list(id).length === 1, 3000, "inbox item");
  assert.equal(s.svc.inbox.list(id)[0].export_id, "e3");
  await until(() => s.events.some((e) => e.type === "export-finished" && e.jobId === "e3" && e.status === "done"), 3000, "finished event");
  await sleep(150);
  assert.equal(s.svc.inbox.list(id).length, 1); // not queued twice
  assert.deepEqual((await s.phone.request({ path: "/phone/v1/exports/running", headers: auth })).json, { exports: [] });
  assert.deepEqual(JSON.parse(fs.readFileSync(watchFile(s), "utf8")), []);
  assert.equal(s.svc.exportWatch.isPolling(), true);
});

test("failed and cancelled exports are dropped with an event", async (t) => {
  for (const status of ["failed", "cancelled"]) {
    const s = await setup(t);
    const { id, auth } = await pairedStart(s);
    await startExport(s, auth);
    s.api.state.e3 = { status, progress: 40, message: "x" };
    await until(() => s.events.some((e) => e.type === "export-finished" && e.status === status && e.deviceId === id), 3000, status);
    assert.equal(s.svc.inbox.list(id).length, 0);
    assert.deepEqual(JSON.parse(fs.readFileSync(watchFile(s), "utf8")), []);
    await s.cleanup();
  }
});

test("watches survive a restart; revoke drops them", async (t) => {
  const s = await setup(t);
  const { id, auth } = await pairedStart(s);
  await startExport(s, auth);
  await s.svc.stop();
  assert.equal(s.svc.exportWatch.isPolling(), false);
  const svc2 = makeService({ dataDir: s.dataDir, api: s.api, phonePort: s.phone.port });
  t.after(() => svc2.stop());
  await svc2.start();
  assert.equal(svc2.exportWatch.list(id).length, 1);
  assert.equal(svc2.exportWatch.isPolling(), true);
  s.api.state.e3 = { status: "done", progress: 100, message: null };
  await until(() => svc2.inbox.list(id).length === 1, 3000, "inbox after restart");

  s.api.state.e3 = { status: "running", progress: 5, message: null };
  svc2.exportWatch.add(id, "e3", "d1");
  assert.equal(svc2.exportWatch.list(id).length, 1);
  svc2.revokeDevice(id);
  assert.deepEqual(svc2.exportWatch.list(id), []);
  assert.deepEqual(JSON.parse(fs.readFileSync(watchFile(s), "utf8")), []);
  assert.equal(svc2.exportWatch.isPolling(), true); // keeps polling to discover desktop-started exports
});

test("other proxied routes are untouched and still stream", async (t) => {
  const s = await setup(t);
  const { auth } = await pairedStart(s);
  const dl = await s.phone.request({ path: "/api/exports/e1/download", headers: { ...auth, range: "bytes=2-4" } });
  assert.equal(dl.status, 206);
  assert.equal(dl.text, "234");
  const post = await s.phone.request({ method: "POST", path: "/api/docs", headers: { ...auth, "content-length": "5" }, body: "hello" });
  assert.equal(post.json.echoed, 5);
  assert.equal(fs.existsSync(watchFile(s)), false); // no watch recorded for non-export routes
});

test("exports not started from the phone are discovered, delivered to the inbox, and delivered waits for every phone", async (t) => {
  const s = await setup(t);
  const { id, auth } = await pairedStart(s);
  s.api.state.e3 = { status: "running", progress: 30, message: "Encoding" };
  s.api.state.active = [{ job_id: "e3", doc_id: "d1", title: "Moby Dick", format: "mp3", status: "running", progress: 30, message: null }];
  const running = await until(async () => {
    const r = await s.phone.request({ path: "/phone/v1/exports/running", headers: auth });
    return r.json.exports.length ? r.json.exports : null;
  }, 3000, "discovered export");
  assert.equal(running[0].job_id, "e3");
  assert.equal(running[0].title, "Moby Dick");
  // discovery polls the plain list: never ?partial=true, so chapter exports are not pushed
  const polls = s.api.seen.filter((r) => r.url.startsWith("/api/exports"));
  assert.ok(polls.length > 0);
  assert.ok(polls.every((r) => r.url === "/api/exports?status=pending,running,done"));
  s.api.state.e3 = { status: "done", progress: 100, message: null };
  s.api.state.active = [];
  await until(() => s.svc.inbox.list(id).length === 1, 3000, "inbox");
  const w = s.svc.exportWatch;
  // single paired phone: forwarded at once
  assert.equal(w.noteDelivered(id, "e3"), true);
});

test("explicit sendToPhone asks ?partial=true; a chapter export queues its chapter title", async (t) => {
  const s = await setup(t);
  const { id } = await pairedStart(s);
  // e4: a chapter export of d2 ("Alice"), listed only behind ?partial=true
  s.api.state.e4 = { doc_id: "d2", status: "done", progress: 100, message: null };
  assert.deepEqual(await s.svc.sendToPhone(id, "e4"), { queued: true });
  assert.ok(s.api.seen.some((r) => r.url === "/api/docs/d2/exports?partial=true"));
  assert.ok(!s.api.seen.some((r) => r.url === "/api/docs/d2/exports"));
  const partial = s.svc.inbox.list(id).find((i) => i.export_id === "e4");
  assert.equal(partial.title, "Alice - Chapters 3-4");
  assert.equal(partial.chapters, "Chapters 3-4"); // so the phone can tell it isn't the whole book
  assert.equal(partial.format, "m4b");
  assert.equal(partial.size_bytes, 1234);
  // a whole-book export keeps the plain title (still fetched with ?partial=true)
  const before = s.api.seen.length;
  assert.deepEqual(await s.svc.sendToPhone(id, "e1"), { queued: true });
  assert.ok(s.api.seen.slice(before).some((r) => r.url === "/api/docs/d1/exports?partial=true"));
  const whole = s.svc.inbox.list(id).find((i) => i.export_id === "e1");
  assert.equal(whole.title, "Moby Dick");
  assert.ok(!("chapters" in whole));
});

test("a watched chapter export says which chapters in the running list", async () => {
  const { createExportWatcher } = require("../src/phone/exportwatch");
  const apiGet = async (p) => {
    if (p === "/api/jobs/e5") return { status: 200, json: { status: "running", progress: 5, message: null } };
    if (p === "/api/docs/d2/exports?partial=true") return { status: 200, json: [{ job_id: "e5", format: "mp3", chapters_label: "Chapter 2" }] };
    return { status: 200, json: { title: "Alice" } };
  };
  const w = createExportWatcher({ phoneDir: fs.mkdtempSync(path.join(os.tmpdir(), "kw-")), apiGet, onDone: async () => {} });
  w.add("a", "e5", "d2");
  await w.tick();
  assert.equal(w.list("a")[0].chapters, "Chapter 2");
  w.stop();
});

test("an export that starts and ends between two ticks still reaches the phone; older ones don't", async () => {
  const { createExportWatcher } = require("../src/phone/exportwatch");
  const list = [{ job_id: "old", doc_id: "d1", status: "done" }];
  const phoneDir = fs.mkdtempSync(path.join(os.tmpdir(), "kw-"));
  const sent = [];
  let phones = ["a", "b"];
  const apiGet = async (p) => {
    if (p.startsWith("/api/exports?")) return { status: 200, json: list };
    if (p.startsWith("/api/jobs/")) return { status: 200, json: { status: "done", progress: 100, message: null } };
    return { status: 200, json: p.includes("/exports") ? [] : { title: "T" } };
  };
  const w = createExportWatcher({ phoneDir, apiGet, onDone: async (d, j) => { sent.push(`${d} ${j}`); }, deviceIds: () => phones });
  await w.tick();
  assert.deepEqual(sent, []);
  list.push({ job_id: "quick", doc_id: "d1", status: "done" });
  await w.tick();
  await w.tick(); // once
  assert.deepEqual(sent, ["a quick", "b quick"]);
  // one a phone asked for goes to that phone only
  w.add("a", "mine", "d1");
  list.push({ job_id: "mine", doc_id: "d1", status: "done" });
  await w.tick();
  await w.tick();
  assert.deepEqual(sent.slice(2), ["a mine"]);
  // made while no phone is paired: not for the one that pairs later
  phones = [];
  await w.tick();
  list.push({ job_id: "between", doc_id: "d1", status: "done" });
  phones = ["c"];
  await w.tick();
  await w.tick();
  assert.equal(sent.length, 3);
  // made just before Kotoba closed: noticed when it opens again
  list.push({ job_id: "last", doc_id: "d1", status: "done" });
  w.stop();
  const again = createExportWatcher({ phoneDir, apiGet, onDone: async (d, j) => { sent.push(`${d} ${j}`); }, deviceIds: () => phones });
  await again.tick();
  assert.deepEqual(sent.slice(3), ["c last"]);
  again.stop();
});

test("noteDelivered with two paired phones waits for both", () => {
  const { createExportWatcher } = require("../src/phone/exportwatch");
  const w = createExportWatcher({ phoneDir: fs.mkdtempSync(path.join(os.tmpdir(), "kw-")), apiGet: async () => ({ status: 404, json: null }), onDone: async () => {}, deviceIds: () => ["a", "b"] });
  assert.equal(w.noteDelivered("a", "unknown"), true); // no record: forward
  // no record after a restart, but the other phone still has it waiting
  const later = createExportWatcher({ phoneDir: fs.mkdtempSync(path.join(os.tmpdir(), "kw-")), apiGet: async () => ({ status: 404, json: null }), onDone: async () => {}, deviceIds: () => ["a", "b"], waitingIn: () => ["a", "b"] });
  assert.equal(later.noteDelivered("a", "x"), false);
});

test("a deleted export is withdrawn from every phone's inbox, a trashed book's too; unknown answers keep it (#241)", async (t) => {
  const s = await setup(t);
  const { id } = await pairedStart(s);
  await s.svc.stop(); // no watcher ticks: reconcile runs only when called
  s.api.state.e4 = { doc_id: "d2", status: "done", progress: 100, message: null };
  // a second (offline) phone with the same exports waiting
  s.svc.inbox.add("other", { exportId: "e1", docId: "d1", title: "Moby Dick", format: "m4b", sizeBytes: 1 });
  s.svc.inbox.add(id, { exportId: "e1", docId: "d1", title: "Moby Dick", format: "m4b", sizeBytes: 1 });
  s.svc.inbox.add(id, { exportId: "e4", docId: "d2", title: "Alice", format: "m4b", sizeBytes: 1 });
  assert.deepEqual(await s.svc.reconcileInbox(), []); // both still there
  assert.equal(s.svc.inbox.pending(id), 2);

  s.api.state.deleted = new Set(["e1"]);
  s.events.length = 0;
  assert.deepEqual(await s.svc.reconcileInbox(), ["e1"]);
  assert.deepEqual(s.svc.inbox.list(id).map((i) => i.export_id), ["e4"]);
  assert.equal(s.svc.inbox.pending("other"), 0);
  assert.ok(s.events.some((e) => e.type === "inbox" && e.deviceId === id && e.pending === 1));
  assert.ok(s.events.some((e) => e.type === "inbox" && e.deviceId === "other" && e.pending === 0));
  // persisted
  const saved = JSON.parse(fs.readFileSync(path.join(s.dataDir, "phone", "inbox.json"), "utf8"));
  assert.deepEqual(Object.keys(saved), [id]);

  // the book goes to the trash: its export is withdrawn too
  s.api.state.trashed = new Set(["d2"]);
  assert.deepEqual(await s.svc.reconcileInbox(), ["e4"]);
  assert.equal(s.svc.inbox.pending(id), 0);
});

test("reconcile keeps items when the api can't say (down or 5xx)", async () => {
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-phone-data-"));
  const svc = new PhoneService({ userDataDir: dataDir, apiSocket: path.join(dataDir, "no.sock"), apiToken: TOKEN });
  svc.inbox.add("p1", { exportId: "e1", docId: "d1", title: "T", format: "m4b", sizeBytes: 1 });
  assert.deepEqual(await svc.reconcileInbox(), []); // api unreachable
  svc._apiGet = async () => ({ status: 500, json: null });
  assert.deepEqual(await svc.reconcileInbox(), []);
  assert.equal(svc.inbox.pending("p1"), 1);
});

test("the watcher's poll round withdraws a deleted export; the phone's inbox poll no longer lists it (#241)", async (t) => {
  const s = await setup(t);
  const { id, auth } = await pairedStart(s);
  assert.deepEqual(await s.svc.sendToPhone(id, "e1"), { queued: true });
  assert.equal((await s.phone.request({ path: "/phone/v1/inbox?wait=0", headers: auth })).json.items.length, 1);
  s.api.state.deleted = new Set(["e1"]);
  await until(() => s.svc.inbox.pending(id) === 0, 3000, "withdrawn by the poll round");
  assert.deepEqual((await s.phone.request({ path: "/phone/v1/inbox?wait=0", headers: auth })).json, { items: [] });
});

test("afterApiDelete: an export delete withdraws at once, a book delete reconciles, others are ignored", async () => {
  const { afterApiDelete } = require("../src/phone");
  const calls = [];
  const svc = { withdrawExport: (x) => calls.push(["withdraw", x]), reconcileInbox: async () => calls.push(["reconcile"]) };
  afterApiDelete(svc, "kotoba://app/api/exports/job_1");
  afterApiDelete(svc, "kotoba://app/api/docs/doc-2");
  afterApiDelete(svc, "kotoba://app/api/docs/doc-2/audio");
  afterApiDelete(svc, "kotoba://app/api/bookmarks/b1");
  afterApiDelete(svc, "not a url");
  assert.deepEqual(calls, [["withdraw", "job_1"], ["reconcile"]]);
});

test("a phone that goes silent is dropped after silentMs, every socket of it; one that keeps talking stays (#257)", async (t) => {
  const quick = { liveCheckMs: 50, silentMs: 700, knownMs: 1e9 }; // knownMs: no redial during the test
  const s = await setup(t, { serviceOpts: { options: quick } });
  const { id, auth } = await pairedStart(s);
  // talking: an authed request every 150 ms for 1.5 s, more than twice silentMs
  const t0 = Date.now();
  while (Date.now() - t0 < 1500) {
    assert.equal((await s.phone.request({ path: "/phone/v1/inbox?wait=0", headers: auth })).status, 200);
    await sleep(150);
  }
  assert.ok(s.svc.dialer.isConnected(id), "a talking phone stays connected");
  assert.ok(!s.events.some((e) => e.type === "disconnected"));
  // silent: one request left open (like the remote stream), then nothing
  const hanging = s.phone.request({ path: "/phone/v1/inbox?wait=20", headers: auth }).catch(() => null);
  const quietFrom = Date.now();
  await until(() => s.events.some((e) => e.type === "disconnected" && e.deviceId === id), 4000, "dropped");
  const took = Date.now() - quietFrom;
  assert.ok(took >= 650, `not before silentMs (${took} ms)`);
  assert.equal(s.svc.dialer.isConnected(id), false);
  await until(() => s.phone.open() === 0, 2000, "every socket closed");
  await hanging;
});

// Two phones and one finished export each has to get.
function twoPhones(over = {}) {
  const { createExportWatcher } = require("../src/phone/exportwatch");
  const phoneDir = fs.mkdtempSync(path.join(os.tmpdir(), "kw-"));
  const st = { paired: ["a", "b"], inbox: new Set(), told: [], failFor: null, phoneDir };
  const apiGet = async (p) => {
    if (p.startsWith("/api/exports?")) return { status: 200, json: [] };
    if (p.startsWith("/api/jobs/")) return { status: 200, json: { status: "done", progress: 100, message: null } };
    return { status: 200, json: p.includes("/exports") ? [] : { title: "T" } };
  };
  const w = createExportWatcher({
    phoneDir,
    apiGet,
    onDone: async (d, j) => {
      if (st.failFor === d) throw new Error("api unreachable");
      st.inbox.add(`${d} ${j}`);
    },
    deviceIds: () => st.paired,
    waitingIn: (j) => st.paired.filter((d) => st.inbox.has(`${d} ${j}`)),
    sendDelivered: async (j) => {
      st.told.push(j);
      return true;
    },
    ...over,
  });
  return { w, st };
}

test("a phone that confirms before the other was even queued doesn't cost the other its file", async () => {
  const { w, st } = twoPhones();
  w.add("a", "e", "d1");
  w.add("b", "e", "d1");
  st.failFor = "b"; // its turn in this tick failed: next time
  await w.tick();
  assert.equal(w.noteDelivered("a", "e"), false);
  st.inbox.delete("a e");
  st.failFor = null;
  await w.tick();
  assert.deepEqual([...st.inbox], ["b e"]);
  assert.equal(w.noteDelivered("b", "e"), true);
  w.stop();
});

test("a phone whose file was queued before a restart is waited for too", async () => {
  const { w, st } = twoPhones();
  st.inbox.add("a e"); // from before
  w.add("b", "e", "d1");
  await w.tick();
  assert.equal(w.noteDelivered("b", "e"), false);
  st.inbox.delete("b e");
  assert.equal(w.noteDelivered("a", "e"), true);
  w.stop();
});

test("the phone a delivered file was held back for is removed: the api is told", async () => {
  const { w, st } = twoPhones();
  st.inbox = new Set(["a e", "b e"]);
  assert.equal(w.noteDelivered("a", "e"), false);
  st.inbox.delete("a e");
  await w.tick();
  assert.deepEqual(st.told, []);
  st.paired = ["a"];
  w.removeDevice("b");
  await w.tick();
  await w.tick(); // once
  assert.deepEqual(st.told, ["e"]);
  w.stop();
});

test("a full disk doesn't stop the watching", async () => {
  const full = { ...fs, writeFileSync: () => { throw Object.assign(new Error("ENOSPC"), { code: "ENOSPC" }); } };
  const { w, st } = twoPhones({ fs: full });
  w.add("a", "e", "d1");
  await w.tick();
  assert.deepEqual([...st.inbox], ["a e"]);
  w.add("a", "f", "d1");
  await w.tick(); // a failed save used to leave the first tick "running" for good
  assert.deepEqual([...st.inbox], ["a e", "a f"]);
  w.stop();
});

test("an export already saved on a phone, its file gone, isn't queued again", async (t) => {
  const s = await setup(t);
  const { id } = await pairedStart(s);
  s.svc._apiGet = async (p) => {
    if (p.startsWith("/api/jobs/")) return { status: 200, json: { doc_id: "d1", kind: "export", status: "done" } };
    if (p.startsWith("/api/docs/d1/exports")) return { status: 200, json: [{ job_id: "e9", status: "done", format: "mp3", size_bytes: null, delivered_at: "x", file_present: false }] };
    return { status: 200, json: { title: "T" } };
  };
  await assert.rejects(s.svc.sendToPhone(id, "e9"), (e) => e.code === "export_not_found");
  assert.equal(s.svc.inbox.pending(id), 0);
});

test("a book restored from the trash still reaches the phone it was waiting for", async (t) => {
  const s = await setup(t);
  const { id, auth } = await pairedStart(s);
  await s.svc.sendToPhone(id, "e1");
  s.api.state.trashed = new Set(["d1"]);
  const list = s.svc._apiGet.bind(s.svc);
  // the real api hides a trashed book's exports as well
  s.svc._apiGet = async (p) => (s.api.state.trashed && p.startsWith("/api/docs/d1/exports") ? { status: 404, json: { detail: "not found" } } : list(p));
  await until(() => s.svc.inbox.pending(id) === 0, 3000, "withdrawn");
  await sleep(150);
  assert.deepEqual((await s.phone.request({ path: "/phone/v1/exports/running", headers: auth })).json, { exports: [] });
  s.api.state.trashed = null;
  await until(() => s.svc.inbox.pending(id) === 1, 3000, "queued again");
  assert.equal(s.svc.inbox.list(id)[0].export_id, "e1");
});

test("a damaged inbox file costs only what is damaged", () => {
  const { createInbox } = require("../src/phone/inbox");
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-inbox-"));
  fs.writeFileSync(path.join(dir, "inbox.json"), JSON.stringify({ a: [null, 3, { id: "1", export_id: "e1" }], b: null, c: "x" }));
  const inbox = createInbox({ phoneDir: dir });
  assert.deepEqual(inbox.exportIds(), ["e1"]);
  assert.deepEqual(inbox.list("b"), []);
  assert.equal(inbox.add("b", { exportId: "e2", docId: "d", title: "T", format: "mp3", sizeBytes: 1 }), 1);
});
