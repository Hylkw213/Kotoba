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
const zlib = require("node:zlib");

const { PhoneService } = require("../src/phone");
const { isAllowed, tokenBucket } = require("../src/phone/server");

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
  const sseClosed = { count: 0 };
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
        if (id === "e1" || id === "e2") return json(res, 200, { id, doc_id: "d1", kind: "export", status: id === "e1" ? "done" : "running", created_at: "x" });
        if (id === "synth1") return json(res, 200, { id, doc_id: "d1", kind: "synthesis", status: "done", created_at: "x" });
        return json(res, 404, { detail: "nope" });
      }
      if (req.url.startsWith("/api/docs/d1/exports")) return json(res, 200, exportsOf.d1);
      if (req.url === "/api/settings") {
        if (req.method === "PUT" && body.toString().includes("bad_value")) return json(res, 422, { detail: [{ loc: ["body", "skip_back_s"], msg: "bad" }] });
        return json(res, 200, { library_folder_path: "/home/u/Books", default_speed: 1.5, auto_rewind: true, skip_back_s: 15, skip_forward_s: 30, start_at_body: false, languages_learning: ["es"] });
      }
      if (/^\/api\/docs\/d1\/(text|chunks)$/.test(req.url) && req.headers["accept-encoding"] === "gzip") {
        // Like the api's GZipMiddleware.
        const data = zlib.gzipSync(JSON.stringify({ chunks: ["é".repeat(5000)] }));
        res.writeHead(200, { "content-type": "application/json", "content-encoding": "gzip", "content-length": data.length });
        return res.end(data);
      }
      if (req.url === "/api/docs/d1") return json(res, 200, { id: "d1", title: "Moby Dick" });
      if (req.url === "/api/docs/d1/settings" && req.method === "PATCH") {
        if (body.toString().includes("nope")) return json(res, 400, { detail: "unknown voice 'nope'" });
        return json(res, 200, { id: "d1", title: "Moby Dick", ...JSON.parse(body.toString()) });
      }
      if (req.url.startsWith("/api/docs/d1/audio/chunk-00001.opus")) {
        const data = Buffer.from("OggS-fake-audio");
        const r = /bytes=(\d+)-(\d+)?/.exec(req.headers.range || "");
        if (r) {
          const start = Number(r[1]);
          const end = r[2] ? Number(r[2]) : data.length - 1;
          res.writeHead(206, { "content-type": "audio/ogg", "content-range": `bytes ${start}-${end}/${data.length}`, "accept-ranges": "bytes" });
          return res.end(data.subarray(start, end + 1));
        }
        res.writeHead(200, { "content-type": "audio/ogg", "cache-control": "public, max-age=31536000, immutable" });
        return res.end(data);
      }
      if (req.url === "/api/phone/remote") {
        // SSE: snapshot now, then a ping + event every 100 ms until the proxy hangs up.
        res.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-cache" });
        res.write("event: desktop_now_playing\ndata: null\n\n");
        let n = 0;
        const iv = setInterval(() => res.write(n++ % 2 ? `event: command\ndata: {"id":"c${n}"}\n\n` : ": ping\n\n"), 100);
        res.on("close", () => {
          clearInterval(iv);
          sseClosed.count++;
        });
        return;
      }
      if (req.url.startsWith("/api/docs/d1/audio/chunk-00009.opus")) return; // still being made
      if (req.url.startsWith("/api/docs/d1/audio/chunk-00002.opus")) return json(res, 404, { status: "pending" });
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
  return { sock, seen, sseClosed, server, close: () => new Promise((r) => server.close(r)) };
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
      // Pooled only once the desktop's TLS 1.3 session ticket is read: since
      // Node 26.15 a request refuses a socket with unread data on it ("socket
      // hang up"), taking it for a stale keep-alive one (#208).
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
          resolve({ status: res.statusCode, headers: res.headers, text, json, raw: Buffer.concat(chunks) });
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

function makeService({ dataDir, api, phonePort, hosts = ["127.0.0.1"], extraHosts = [], interfaces = () => ({}), options = {}, timeouts, desktopName = "testbox", samplesDirs = [] }) {
  return new PhoneService({
    samplesDirs,
    userDataDir: dataDir,
    apiSocket: api.sock,
    apiToken: TOKEN,
    desktopName,
    appVersion: "1.2.3",
    timeouts,
    dialer: { enumerate: () => hosts, extraHosts, interfaces, options: { ...FAST, ports: [phonePort], ...options } },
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

// Requests at the api, without the desktop's own look at the exports once a phone pairs.
const asked = (api) => api.seen.filter((r) => !r.url.startsWith("/api/exports?")).length;

test("allowlist: exact routes and id validation", () => {
  assert.ok(isAllowed("GET", "/api/docs"));
  assert.ok(isAllowed("POST", "/api/docs"));
  assert.ok(isAllowed("PUT", "/api/docs/abc_-1/position"));
  // The Library's book menu: Trash (soft delete), re-extract, details.
  assert.ok(isAllowed("DELETE", "/api/docs/abc"));
  assert.ok(!isAllowed("DELETE", "/api/docs/trash/abc"));
  assert.ok(!isAllowed("POST", "/api/docs/abc/restore"));
  assert.ok(isAllowed("POST", "/api/docs/abc/reextract"));
  assert.ok(isAllowed("GET", "/api/bookmarks"));
  // Collections: everything but reordering.
  assert.ok(isAllowed("GET", "/api/collections"));
  assert.ok(isAllowed("POST", "/api/collections"));
  assert.ok(isAllowed("PATCH", "/api/collections/abc"));
  assert.ok(isAllowed("DELETE", "/api/collections/abc"));
  assert.ok(isAllowed("PUT", "/api/collections/abc/items/d"));
  assert.ok(isAllowed("DELETE", "/api/collections/abc/items/d"));
  assert.ok(!isAllowed("PUT", "/api/collections/order"));
  assert.ok(!isAllowed("PUT", "/api/collections/abc/items"));
  // The preparation queue: add, move to the front, take out; not reorder,
  // pause or retry.
  assert.ok(isAllowed("POST", "/api/generation/queue"));
  assert.ok(isAllowed("POST", "/api/generation/queue/batch"));
  assert.ok(isAllowed("DELETE", "/api/generation/queue/d1"));
  assert.ok(!isAllowed("POST", "/api/generation/order"));
  assert.ok(!isAllowed("PUT", "/api/generation/paused"));
  assert.ok(!isAllowed("POST", "/api/generation/retry/d1"));
  assert.ok(isAllowed("POST", "/api/docs/abc/bookmarks"));
  assert.ok(isAllowed("POST", "/api/docs/abc/audio/bundle"));
  assert.ok(!isAllowed("GET", "/api/docs/abc/audio/bundle"));
  assert.ok(isAllowed("DELETE", "/api/bookmarks/abc-123"));
  assert.ok(!isAllowed("GET", "/api/docs/abc/bookmarks"));
  assert.ok(!isAllowed("PATCH", "/api/bookmarks/abc"));
  assert.ok(!isAllowed("POST", "/api/bookmarks"));
  assert.ok(!isAllowed("DELETE", "/api/bookmarks"));
  assert.ok(isAllowed("POST", "/api/stats/sessions"));
  assert.ok(!isAllowed("GET", "/api/stats"));
  assert.ok(!isAllowed("DELETE", "/api/stats"));
  assert.ok(!isAllowed("DELETE", "/api/stats/sessions"));
  assert.ok(isAllowed("POST", "/api/exports/e1/delivered"));
  assert.ok(!isAllowed("GET", "/api/exports/e1/delivered"));
  assert.ok(!isAllowed("DELETE", "/api/exports/e1"));
  assert.ok(!isAllowed("GET", "/api/docs/a.b"));
  assert.ok(!isAllowed("GET", "/api/docs/" + "a".repeat(129)));
  // Only the one app setting; no other method on it.
  assert.ok(isAllowed("GET", "/api/settings"));
  assert.ok(isAllowed("PUT", "/api/settings"));
  assert.ok(!isAllowed("POST", "/api/settings"));
  // Language learning: reading, looking up and the word list; not pairing.
  assert.ok(isAllowed("GET", "/api/docs/abc/reference/text"));
  assert.ok(isAllowed("GET", "/api/docs/abc/words"));
  assert.ok(isAllowed("GET", "/api/words"));
  assert.ok(isAllowed("GET", "/api/words/lookup"));
  assert.ok(isAllowed("POST", "/api/words/in-sentence"));
  assert.ok(!isAllowed("POST", "/api/words/matches"));
  assert.ok(isAllowed("GET", "/api/learning/say"));
  assert.ok(isAllowed("PUT", "/api/words/zh/%E5%AD%A6%E4%B9%A0"));
  assert.ok(!isAllowed("PUT", "/api/words/zh/.."));
  assert.ok(!isAllowed("PUT", "/api/words/zh/a/b"));
  assert.ok(!isAllowed("GET", "/api/words/export/csv"));
  assert.ok(isAllowed("PUT", "/api/docs/abc/reference"));
  assert.ok(isAllowed("DELETE", "/api/docs/abc/reference"));
  assert.ok(isAllowed("POST", "/api/docs/abc/reference/retry"));
  assert.ok(!isAllowed("POST", "/api/docs/abc/reference/fixes"));
  assert.ok(!isAllowed("PUT", "/api/docs/abc/reference/chapters"));
  assert.ok(isAllowed("GET", "/api/learning/models"));
  assert.ok(!isAllowed("PUT", "/api/learning/models/translator"));
  assert.ok(!isAllowed("DELETE", "/api/learning/models/translator"));
  assert.ok(isAllowed("GET", "/api/learning/dictionaries"));
  assert.ok(isAllowed("GET", "/api/learning/dictionaries/es"));
  assert.ok(isAllowed("PUT", "/api/learning/dictionaries/es/en"));
  assert.ok(!isAllowed("DELETE", "/api/learning/dictionaries/es/en"));
  assert.ok(!isAllowed("DELETE", "/api/settings"));
  assert.ok(!isAllowed("GET", "/api/settings/x"));
  assert.ok(!isAllowed("GET", "/api/docs/abc/events"));
  assert.ok(!isAllowed("GET", "/api/docs/../settings"));
});

test("settings: a phone reads and writes only the player settings and the languages read", async (t) => {
  const { api, phone, pair } = await setup(t);
  const { res: paired } = await pair();
  const auth = authOf(paired.json);

  const got = await phone.request({ path: "/api/settings", headers: auth });
  assert.equal(got.status, 200);
  assert.deepEqual(got.json, { auto_rewind: true, skip_back_s: 15, skip_forward_s: 30, start_at_body: false, languages_learning: ["es"] });

  const put = await phone.request({
    method: "PUT",
    path: "/api/settings",
    headers: { ...auth, "content-type": "application/json" },
    body: JSON.stringify({ library_folder_path: "/home/u", default_speed: 3, auto_rewind: false, skip_back_s: 10 }),
  });
  assert.equal(put.status, 200);
  assert.equal(put.json.library_folder_path, undefined);
  const sent = api.seen.filter((r) => r.method === "PUT" && r.url === "/api/settings").pop();
  assert.deepEqual(JSON.parse(sent.body.toString()), { auto_rewind: false, skip_back_s: 10 });
  assert.equal(sent.headers.authorization, `Bearer ${TOKEN}`);

  // Validation errors still reach the phone; a non-object body never reaches the api.
  const bad = await phone.request({ method: "PUT", path: "/api/settings", headers: { ...auth, "content-type": "application/json" }, body: JSON.stringify({ skip_back_s: "bad_value" }) });
  assert.equal(bad.status, 422);
  const before = api.seen.length;
  const arr = await phone.request({ method: "PUT", path: "/api/settings", headers: { ...auth, "content-type": "application/json" }, body: "[1]" });
  assert.equal(arr.status, 400);
  assert.equal(api.seen.length, before);
});

test("allowlist: the Prepare sheet's routes, and nothing that changes a model", () => {
  assert.ok(isAllowed("GET", "/api/models"));
  assert.ok(!isAllowed("PUT", "/api/models/zonos"));
  assert.ok(!isAllowed("DELETE", "/api/models/zonos/download"));
  assert.ok(isAllowed("GET", "/api/engines/kokoro/voices/af_heart/preview.opus"));
  assert.ok(!isAllowed("GET", "/api/engines/kokoro/voices/a.b/preview.opus"));
  assert.ok(!isAllowed("POST", "/api/engines/kokoro/voices/blends"));
  assert.ok(isAllowed("PATCH", "/api/docs/d1/settings"));
  assert.ok(isAllowed("PATCH", "/api/docs/d1/details"));
  assert.ok(!isAllowed("PUT", "/api/docs/d1/settings"));
});

test("doc settings: a phone changes only a book's voice and finished", async (t) => {
  const { api, phone, pair } = await setup(t);
  const { res: paired } = await pair();
  const auth = authOf(paired.json);
  const headers = { ...auth, "content-type": "application/json" };

  const ok = await phone.request({
    method: "PATCH",
    path: "/api/docs/d1/settings",
    headers,
    body: JSON.stringify({ engine_id: "kitten", voice_id: "en_iris", finished: true, speed: 3, ephemeral: true }),
  });
  assert.equal(ok.status, 200);
  const sent = api.seen.filter((r) => r.method === "PATCH").pop();
  assert.deepEqual(JSON.parse(sent.body.toString()), { engine_id: "kitten", voice_id: "en_iris", finished: true });
  assert.equal(sent.headers.authorization, `Bearer ${TOKEN}`);

  // The api's errors reach the phone.
  const bad = await phone.request({ method: "PATCH", path: "/api/docs/d1/settings", headers, body: JSON.stringify({ voice_id: "nope" }) });
  assert.equal(bad.status, 400);

  // Nothing the phone may change (or an odd id): never reaches the api.
  const before = api.seen.length;
  for (const body of [JSON.stringify({ speed: 2 }), JSON.stringify({ finished: "yes" }), JSON.stringify({ voice_id: "../x" }), "[1]", "not json"]) {
    const r = await phone.request({ method: "PATCH", path: "/api/docs/d1/settings", headers, body });
    assert.equal(r.status, 400);
  }
  assert.equal(api.seen.length, before);
});

test("voice samples: the shipped clip, read from disk; nothing else", async (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-samples-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  fs.mkdirSync(path.join(dir, "kitten"));
  fs.writeFileSync(path.join(dir, "kitten", "en_iris.opus"), "OggS-iris");
  fs.writeFileSync(path.join(dir, "secret.opus"), "nope");
  const { api, phone, pair } = await setup(t, { serviceOpts: { samplesDirs: [path.join(dir, "missing"), dir] } });
  const { res: paired } = await pair();
  const auth = authOf(paired.json);

  const before = asked(api);
  const ok = await phone.request({ path: "/phone/v1/voice-samples/kitten/en_iris.opus", headers: auth });
  assert.equal(ok.status, 200);
  assert.equal(ok.headers["content-type"], "audio/ogg");
  assert.equal(ok.text, "OggS-iris");
  assert.equal(asked(api), before); // never asks the api (no synthesis)

  const none = await phone.request({ path: "/phone/v1/voice-samples/kitten/mine.opus", headers: auth });
  assert.equal(none.status, 404);
  for (const p of ["/phone/v1/voice-samples/kitten/../secret.opus", "/phone/v1/voice-samples/secret.opus", "/phone/v1/voice-samples/kitten/en_iris.wav"]) {
    const r = await phone.request({ path: p, headers: auth });
    assert.equal(r.status, 404, p);
  }
  const anon = await phone.request({ path: "/phone/v1/voice-samples/kitten/en_iris.opus" });
  assert.equal(anon.status, 401);
});

test("pickDocSettings keeps only what a phone may change", () => {
  const { pickDocSettings } = require("../src/phone/server");
  assert.deepEqual(pickDocSettings({ engine_id: "zonos", voice_id: "v1", finished: true, speed: 2 }), { engine_id: "zonos", voice_id: "v1", finished: true });
  assert.deepEqual(pickDocSettings({ finished: false }), { finished: false });
  assert.deepEqual(pickDocSettings({ learning: true, ephemeral: false }), { learning: true, ephemeral: false });
  assert.deepEqual(pickDocSettings({ learning: "yes", ephemeral: true }), {});
  assert.deepEqual(pickDocSettings({ engine_id: 3, voice_id: "a b", finished: 1 }), {});
  assert.deepEqual(pickDocSettings(null), {});
  assert.deepEqual(pickDocSettings([1]), {});
});

test("pickPhoneSettings keeps only the phone's settings", () => {
  const { pickPhoneSettings } = require("../src/phone/server");
  assert.deepEqual(pickPhoneSettings({ start_at_body: true, languages_read: ["en"], languages_learning: ["es"], library_folder_path: "/", __proto__: { auto_rewind: true } }), { start_at_body: true, languages_read: ["en"] });
  assert.deepEqual(pickPhoneSettings(null), {});
  assert.deepEqual(pickPhoneSettings([1]), {});
});

test("allowlist: book images need a strict file name", () => {
  assert.ok(isAllowed("GET", "/api/docs/d1/images/871648790cc3f8b7.jpg"));
  assert.ok(isAllowed("GET", "/api/docs/d1/images/a_B-9.webp"));
  assert.ok(!isAllowed("POST", "/api/docs/d1/images/a.jpg"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/images"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/images/a.svg"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/images/a"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/images/../a.jpg"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/images/x/a.jpg"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/images/a.b.jpg"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/images/" + "a".repeat(129) + ".jpg"));
});

test("allowlist: streaming playback routes are exact", () => {
  assert.ok(isAllowed("GET", "/api/docs/d1/chunks"));
  assert.ok(isAllowed("GET", "/api/docs/d1/text"));
  assert.ok(!isAllowed("POST", "/api/docs/d1/text"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/text/extra"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/text.json"));
  assert.ok(isAllowed("GET", "/api/docs/d1/audio/durations"));
  assert.ok(isAllowed("GET", "/api/docs/d1/synthesis"));
  assert.ok(isAllowed("GET", "/api/docs/d1/audio/chunk-00012.opus"));
  assert.ok(isAllowed("GET", "/api/docs/d1/audio/chunk-00012.webm"));
  assert.ok(isAllowed("GET", "/api/docs/d1/audio/chunk-00012.json"));
  assert.ok(isAllowed("POST", "/api/docs/d1/synthesis/priority"));
  assert.ok(isAllowed("POST", "/api/docs/d1/synthesis/pause"));
  assert.ok(!isAllowed("POST", "/api/docs/d1/synthesis/resume"));
  assert.ok(isAllowed("POST", "/api/docs/d1/synthesis/all"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/synthesis/all"));
  assert.ok(isAllowed("DELETE", "/api/docs/d1/synthesis/all"));
  assert.ok(!isAllowed("DELETE", "/api/docs/d1/synthesis/all/x"));
  assert.ok(!isAllowed("POST", "/api/docs/d1/synthesis/all/x"));
  assert.ok(!isAllowed("POST", "/api/docs/../synthesis/all"));
  // the preparation queue is readable; the book menu adds to it (see above),
  // nothing reorders or pauses it
  assert.ok(isAllowed("GET", "/api/generation"));
  assert.ok(!isAllowed("PUT", "/api/generation"));
  assert.ok(!isAllowed("GET", "/api/generation/queue"));
  assert.ok(!isAllowed("POST", "/api/generation/all"));
  // wrong methods
  assert.ok(!isAllowed("POST", "/api/docs/d1/chunks"));
  assert.ok(!isAllowed("DELETE", "/api/docs/d1/audio/chunk-00012.opus"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/synthesis/priority"));
  // never the other synthesis controls (pause only drops the phone's own
  // "listening now" mark, #346), events, or deleting audio
  assert.ok(!isAllowed("POST", "/api/docs/d1/synthesis/resume"));
  assert.ok(!isAllowed("DELETE", "/api/docs/d1/audio"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/events"));
  // chunk id must be a plain id: no traversal, no extra extensions or segments
  assert.ok(!isAllowed("GET", "/api/docs/d1/audio/..opus"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/audio/../../settings.opus"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/audio/a/b.opus"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/audio/a.b.opus"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/audio/chunk-1.mp3"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/audio/.opus"));
  assert.ok(!isAllowed("GET", "/api/docs/d1/audio/" + "a".repeat(129) + ".opus"));
  assert.ok(!isAllowed("GET", "/api/docs/../audio/durations"));
});

test("pairing via sweep, hello, allowlisted proxy, Range, 404, 401, last_ip", async (t) => {
  const s = await setup(t);
  await s.svc.start();
  assert.equal(s.svc.status().searching, false); // nothing paired, no pairing yet

  // wrong code over a swept socket
  const { uri } = await s.svc.createPairing();
  assert.match(uri, /^kotoba-pair:\?v=2&id=[0-9a-f-]+&name=testbox&fp=[0-9a-f]{64}&code=\S+$/);
  assert.ok(!uri.includes("hosts=") && !uri.includes("port="));
  assert.equal(s.svc.status().searching, true);
  const bad = await s.phone.request({ method: "POST", path: "/phone/v1/pair", body: JSON.stringify({ code: "nope", device_name: "x" }) });
  assert.equal(bad.status, 401);

  const code = new URL(uri.replace("kotoba-pair:", "kotoba-pair://x")).searchParams.get("code");
  const paired = await s.phone.request({ method: "POST", path: "/phone/v1/pair", body: JSON.stringify({ code, device_name: "Pixel 8" }) });
  assert.equal(paired.status, 200);
  const { device_id, device_secret, desktop_id, desktop_name } = paired.json;
  assert.equal(desktop_name, "testbox");
  assert.equal(paired.json.app_version, "1.2.3");
  assert.equal(desktop_id, s.identity.desktopId);
  assert.ok(s.events.some((e) => e.type === "paired" && e.device.name === "Pixel 8"));
  await until(() => s.events.some((e) => e.type === "connected" && e.deviceId === device_id), 3000, "connected event");
  assert.ok(s.events.some((e) => e.type === "searching" && e.active === true));
  assert.equal(s.svc.status().searching, false);
  assert.deepEqual(s.svc.status().devices.map((d) => [d.id, d.connected, d.lastIp]), [[device_id, true, "127.0.0.1"]]);
  // code is one-time
  const again = await s.phone.request({ method: "POST", path: "/phone/v1/pair", body: JSON.stringify({ code, device_name: "x" }) });
  assert.equal(again.status, 401);

  const stored = JSON.parse(fs.readFileSync(path.join(s.dataDir, "phone", "devices.json"), "utf8"));
  assert.equal(stored[0].last_ip, "127.0.0.1");
  assert.equal(stored[0].last_port, s.phone.port);

  const auth = authOf(paired.json);
  const hello = await s.phone.request({ path: "/phone/v1/hello", headers: auth });
  assert.deepEqual(hello.json, { desktop_id, desktop_name: "testbox", api_version: 1, app_version: "1.2.3" });
  assert.equal(typeof s.svc.listDevices()[0].lastSeenAt, "number");

  const docs = await s.phone.request({ path: "/api/docs?limit=5", headers: auth });
  assert.equal(docs.status, 200);
  assert.deepEqual(docs.json, { ok: true, echoed: 0 });
  assert.equal(docs.headers["set-cookie"], undefined);
  const seen = s.api.seen.at(-1);
  assert.equal(seen.url, "/api/docs?limit=5");
  assert.equal(seen.headers.authorization, `Bearer ${TOKEN}`);
  assert.equal(seen.headers.host, "kotoba");
  assert.ok(!JSON.stringify(seen.headers).includes(device_secret));

  const post = await s.phone.request({ method: "POST", path: "/api/docs", headers: { ...auth, "content-type": "application/octet-stream", "content-length": "5" }, body: "hello" });
  assert.equal(post.json.echoed, 5);
  assert.equal(s.api.seen.at(-1).body.toString(), "hello");

  const before = s.api.seen.length;
  assert.equal((await s.phone.request({ path: "/api/docs/d1/events", headers: auth })).status, 404);
  assert.equal((await s.phone.request({ method: "DELETE", path: "/api/docs/abc/audio", headers: auth })).status, 404);
  assert.equal((await s.phone.request({ path: "/", headers: auth })).status, 404);
  assert.equal((await s.phone.request({ method: "DELETE", path: "/api/exports/e1", headers: auth })).status, 404);
  assert.equal(s.api.seen.length, before);

  // delivered is proxied through to the api.
  await s.phone.request({ method: "POST", path: "/api/exports/e1/delivered", headers: auth });
  assert.equal(s.api.seen.length, before + 1);
  assert.equal(s.api.seen.at(-1).url, "/api/exports/e1/delivered");
  assert.equal(s.api.seen.at(-1).method, "POST");
  const before2 = s.api.seen.length;

  assert.equal((await s.phone.request({ path: "/api/docs" })).status, 401);
  assert.equal((await s.phone.request({ path: "/api/docs", headers: { authorization: `Bearer ${device_id}.wrong` } })).status, 401);
  assert.equal(s.api.seen.length, before2);

  const ranged = await s.phone.request({ path: "/api/exports/e1/download", headers: { ...auth, range: "bytes=2-5" } });
  assert.equal(ranged.status, 206);
  assert.equal(ranged.text, "2345");
  assert.equal(ranged.headers["content-range"], "bytes 2-5/10");
  assert.equal(s.api.seen.at(-1).headers.range, "bytes=2-5");
});

test("streaming routes: query strings, Range, 404-not-ready and priority POST body pass through", async (t) => {
  const s = await setup(t);
  await s.svc.start();
  const { res: paired } = await s.pair();
  const auth = authOf(paired.json);
  const q = "e=kokoro&v=af_heart&s=1.0";
  const ok = await s.phone.request({ path: `/api/docs/d1/audio/chunk-00001.opus?${q}`, headers: auth });
  assert.equal(ok.status, 200);
  assert.equal(ok.text, "OggS-fake-audio");
  assert.equal(ok.headers["content-type"], "audio/ogg");
  assert.equal(s.api.seen.at(-1).url, `/api/docs/d1/audio/chunk-00001.opus?${q}`);
  const part = await s.phone.request({ path: `/api/docs/d1/audio/chunk-00001.opus?${q}`, headers: { ...auth, range: "bytes=1-3" } });
  assert.equal(part.status, 206);
  assert.equal(part.text, "ggS");
  assert.equal(part.headers["content-range"], "bytes 1-3/15");
  const notReady = await s.phone.request({ path: `/api/docs/d1/audio/chunk-00002.opus?${q}`, headers: auth });
  assert.equal(notReady.status, 404);
  assert.deepEqual(notReady.json, { status: "pending" });
  const body = JSON.stringify({ chunk_ids: ["chunk-00002", "chunk-00003"] });
  const prio = await s.phone.request({ method: "POST", path: "/api/docs/d1/synthesis/priority", headers: { ...auth, "content-type": "application/json", "content-length": String(Buffer.byteLength(body)) }, body });
  assert.equal(prio.status, 200);
  const seen = s.api.seen.at(-1);
  assert.equal(seen.method, "POST");
  assert.equal(seen.url, "/api/docs/d1/synthesis/priority");
  assert.equal(seen.body.toString(), body);
  for (const p of ["/api/docs/d1/chunks", "/api/docs/d1/audio/durations?e=a&v=b", "/api/docs/d1/synthesis?e=a&v=b"]) {
    const r = await s.phone.request({ path: p, headers: auth });
    assert.equal(r.status, 200, p);
    assert.equal(s.api.seen.at(-1).url, p);
  }
});

test("oversized declared upload is 413 and never reaches the api", async (t) => {
  const s = await setup(t);
  const { res } = await s.pair();
  const auth = authOf(res.json);
  const before = asked(s.api);
  const r = await s.phone.request({ method: "POST", path: "/api/docs", headers: { ...auth, "content-length": String(1024 ** 3 + 1) } });
  assert.equal(r.status, 413);
  assert.equal(asked(s.api), before);
});

test("/pair: token bucket limits to ~10/s; a failed attempt closes the socket but keeps the live code", async (t) => {
  let clock = 0;
  const allow = tokenBucket(10, () => clock);
  const first = Array.from({ length: 15 }, () => allow());
  assert.equal(first.filter(Boolean).length, 10);
  clock += 1000;
  assert.equal(allow(), true);

  const s = await setup(t);
  await s.svc.createPairing();
  const sock = await until(() => s.phone.idle[0], 3000, "swept socket");
  s.phone.idle.length = 0;
  const closed = new Promise((r) => sock.once("close", r));
  assert.equal((await s.phone.request({ socket: sock, method: "POST", path: "/phone/v1/pair", body: JSON.stringify({ code: "nope" }) })).status, 401);
  await closed;
  assert.equal(s.svc.pairing.isActive(), true);
});

test("/pair: an ip with 20 failures gets 429, the code itself stays valid", async (t) => {
  const s = await setup(t);
  await s.svc.createPairing();
  const sock = await until(() => s.phone.idle[0], 3000, "swept socket");
  s.phone.idle.length = 0;
  for (let i = 0; i < 20; i++) s.svc.pairing.attempt("wrong", "127.0.0.1");
  const r = await s.phone.request({ socket: sock, method: "POST", path: "/phone/v1/pair", body: JSON.stringify({ code: "nope" }) });
  assert.equal(r.status, 429);
  assert.equal(s.svc.pairing.isActive(), true);
  assert.equal(s.svc.pairing.blocked("192.168.1.50"), false);
});

test("a phone that pins a different fingerprint is never served", async (t) => {
  const s = await setup(t, { phoneOpts: { pin: "00".repeat(32) } });
  await s.svc.createPairing();
  await until(() => s.phone.accepted() >= 3, 3000, "repeated sweep dials");
  await sleep(150);
  assert.equal(s.phone.idle.length, 0);
  assert.deepEqual(s.svc.dialer.snapshot().filter((e) => e.idle || e.used).length, 0);
  assert.equal(s.api.seen.length, 0);
  assert.equal(s.svc.listDevices().length, 0);
});

test("a swept socket that handshakes but fails auth is closed and not retried until the next sweep", async (t) => {
  const api = await fakeApi();
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-phone-data-"));
  const identity = await require("../src/phone/identity").loadOrCreate({ phoneDir: path.join(dataDir, "phone") });
  const phone = await fakePhone({ fingerprint: identity.fingerprint });
  const svc = makeService({ dataDir, api, phonePort: phone.port });
  t.after(async () => {
    await svc.stop();
    await phone.close();
    await api.close();
  });
  svc.devices.pair("Someone"); // a paired device (no address yet) so the service sweeps
  await svc.start();
  const sock = await until(() => phone.idle[0], 3000, "swept socket");
  phone.idle.length = 0;
  const closed = new Promise((r) => sock.once("close", r));
  const res = await phone.request({ socket: sock, path: "/api/docs", headers: { authorization: "Bearer nope.nope" } });
  assert.equal(res.status, 401);
  await closed;
  const n = phone.accepted();
  await sleep(600); // many known/net ticks pass; no sweep is due (2 min), so no retry
  assert.equal(phone.accepted(), n);
  assert.equal(svc.status().devices[0].connected, false);
});

test("a swept socket that never speaks TLS is dropped at the handshake timeout", async (t) => {
  const s = await setup(t, { phoneOpts: { handshake: false }, serviceOpts: { options: { handshakeMs: 150 } } });
  await s.svc.createPairing();
  const t0 = Date.now();
  await until(() => s.phone.accepted() >= 1, 2000, "first dial");
  await until(() => s.phone.open() === 0, 2000, "dialer to close it");
  assert.ok(Date.now() - t0 < 1500);
});

test("pool keeps 2 idle sockets and replaces used ones; max 8 per phone", async (t) => {
  const s = await setup(t);
  const { res } = await s.pair();
  const auth = authOf(res.json);
  await until(() => s.phone.idle.length === 2, 3000, "2 idle");
  const dialed = s.phone.accepted();
  await s.phone.request({ path: "/phone/v1/hello", headers: auth });
  await until(() => s.phone.idle.length === 2 && s.phone.accepted() > dialed, 3000, "replacement");
  await sleep(150);
  assert.equal(s.phone.idle.length, 2); // never grows past the target
  // hold 6 long-polls open: used sockets don't count as idle, total stays <= 8
  const polls = [];
  for (let i = 0; i < 6; i++) polls.push(s.phone.request({ path: "/phone/v1/inbox?wait=2", headers: auth }));
  await until(() => s.phone.open() >= 8, 3000, "8 sockets");
  await sleep(250);
  assert.ok(s.phone.open() <= 8, `open=${s.phone.open()}`);
  const snap = s.svc.dialer.snapshot();
  assert.equal(snap.length, 1);
  assert.ok(snap[0].idle + snap[0].used + snap[0].pending <= 8);
  const results = await Promise.all(polls);
  assert.ok(results.every((r) => r.status === 200));
  await until(() => s.phone.idle.length === 2, 3000, "back to 2 idle");
});

test("dead idle sockets are dropped and redialed", async (t) => {
  const s = await setup(t);
  await s.pair();
  await until(() => s.phone.idle.length === 2, 3000, "2 idle");
  s.phone.idle[0].destroy();
  await until(() => s.phone.idle.length === 2, 3000, "redialed");
});

test("a phone back from a dropped link, with none of its sockets left, is dialed anew", async (t) => {
  const { phone, svc, pair } = await setup(t, { serviceOpts: { extraHosts: ["127.0.0.1"], options: { quietMs: 400, quietAgainMs: 60000 } } });
  const { res } = await pair();
  const headers = authOf(res.json);
  assert.equal((await phone.request({ path: "/phone/v1/hello", headers })).status, 200); // on screen
  // The remote stream, and a request the phone never got an answer to.
  const stream = await until(() => phone.idle.shift(), 3000, "a socket");
  stream.write(`GET /api/phone/remote HTTP/1.1\r\nhost: kotoba-desktop\r\nauthorization: ${headers.authorization}\r\n\r\n`);
  await until(() => phone.idle.length === 2, 3000, "two idle ones");
  await sleep(100);
  // Android drops the phone's sockets with the Wi-Fi; the desktop isn't told.
  phone.idle.splice(0);
  stream.resume();
  let streamClosed = false;
  stream.on("close", () => (streamClosed = true));
  const socket = await until(() => phone.idle.shift(), 3000, "a new socket though two look idle");
  assert.equal(streamClosed, false, "a quiet phone keeps what it has");
  assert.equal((await phone.request({ path: "/phone/v1/hello", headers, socket })).status, 200);
  await until(() => streamClosed, 1000, "the stream from before to be closed");
  assert.ok(svc.dialer.isConnected(res.json.device_id));
});

test("a phone that says it starts over gets its old sockets closed, and those it uses now kept", async (t) => {
  const { phone, pair } = await setup(t);
  const { res } = await pair();
  const headers = authOf(res.json);
  const remote = async () => {
    const socket = await until(() => phone.idle.shift(), 3000, "a socket");
    socket.write(`GET /api/phone/remote HTTP/1.1\r\nhost: kotoba-desktop\r\nauthorization: ${headers.authorization}\r\n\r\n`);
    socket.resume();
    const s = { closed: false };
    socket.on("close", () => (s.closed = true));
    return s;
  };
  // As many as it may have: nothing new could be dialed for it.
  const old = [];
  for (let i = 0; i < 6; i++) old.push(await remote());
  await until(() => phone.idle.length === 2, 3000, "the last two");
  await sleep(100);
  const now = await remote();
  const socket = phone.idle.pop();
  assert.equal((await phone.request({ path: "/phone/v1/hello?fresh=1", headers, socket })).status, 200);
  await until(() => old.slice(0, 5).every((s) => s.closed), 1000, "the old ones to be closed");
  await until(() => phone.idle.length === 2, 3000, "new ones");
  assert.equal(now.closed, false);
});

test("a quiet phone that has no use for a new socket isn't dialed over and over", async (t) => {
  const { phone, svc, pair } = await setup(t, { serviceOpts: { extraHosts: ["127.0.0.1"], options: { quietMs: 200, quietAgainMs: 60000, quietAgainMaxMs: 60000 } } });
  const { res } = await pair();
  assert.equal((await phone.request({ path: "/phone/v1/hello", headers: authOf(res.json) })).status, 200);
  await until(() => phone.idle.length === 2, 3000, "two idle ones");
  const before = phone.accepted();
  await sleep(1500);
  assert.equal(phone.accepted(), before + 1);
  assert.equal(phone.idle.length, 2);
  assert.ok(svc.dialer.isConnected(res.json.device_id));
});

test("a request that waits for its answer survives the phone starting over, for a while", async (t) => {
  const { phone, pair, api } = await setup(t, { serviceOpts: { options: { oldMs: 700 } } });
  const { res } = await pair();
  const headers = authOf(res.json);
  // Never answered by the api: as while audio is being made.
  const socket = await until(() => phone.idle.shift(), 3000, "a socket");
  let closed = false;
  socket.on("close", () => (closed = true));
  socket.write(`GET /api/docs/d1/audio/chunk-00009.opus HTTP/1.1\r\nhost: kotoba-desktop\r\nauthorization: ${headers.authorization}\r\n\r\n`);
  socket.resume();
  await until(() => api.seen.some((r) => r.url === "/api/docs/d1/audio/chunk-00009.opus"), 2000, "the request");
  await until(() => phone.idle.length === 2, 3000, "two idle ones");
  phone.idle.shift().destroy();
  await until(() => phone.idle.length === 2, 3000, "a newer one");
  assert.equal((await phone.request({ path: "/phone/v1/hello?fresh=1", headers, socket: phone.idle.pop() })).status, 200);
  await sleep(300);
  assert.equal(closed, false);
  await until(() => closed, 2000, "it to be given up");
});

test("a phone whose app isn't on screen is left alone, and so is what it has open", async (t) => {
  const { phone, svc, pair } = await setup(t, { serviceOpts: { extraHosts: ["127.0.0.1"], options: { quietMs: 200, quietAwayMs: 60000 } } });
  const { res } = await pair();
  const headers = authOf(res.json);
  await phone.request({ path: "/phone/v1/hello?fresh=1", headers });
  await sleep(500);
  await phone.request({ path: "/phone/v1/exports/running", headers }); // no hello for a while
  await until(() => phone.idle.length === 2, 3000, "two idle ones");
  await sleep(100);
  const before = phone.accepted();
  await sleep(1000);
  assert.equal(phone.accepted(), before);
  assert.ok(svc.dialer.isConnected(res.json.device_id));
});

test("a hello from a phone that lost nothing closes nothing", async (t) => {
  const { phone, pair } = await setup(t, { serviceOpts: { extraHosts: ["127.0.0.1"], options: { quietMs: 300, quietAgainMs: 60000 } } });
  const { res } = await pair();
  const headers = authOf(res.json);
  await phone.request({ path: "/phone/v1/hello?fresh=1", headers });
  const stream = await until(() => phone.idle.shift(), 3000, "a socket");
  stream.write(`GET /api/phone/remote HTTP/1.1\r\nhost: kotoba-desktop\r\nauthorization: ${headers.authorization}\r\n\r\n`);
  stream.resume();
  let closed = false;
  stream.on("close", () => (closed = true));
  await until(() => phone.idle.length === 2, 3000, "two idle ones");
  const before = phone.accepted();
  await until(() => phone.accepted() > before, 3000, "a probe");
  await sleep(100);
  assert.equal((await phone.request({ path: "/phone/v1/hello?fresh=0", headers, socket: phone.idle.pop() })).status, 200);
  await sleep(200);
  assert.equal(closed, false);
});

test("a phone that was paired again isn't dialed for its old pairing too", async (t) => {
  const { phone, svc, pair } = await setup(t, { serviceOpts: { extraHosts: ["127.0.0.1"], options: { quietMs: 200, quietAwayMs: 400 } } });
  const old = await pair();
  const again = await pair();
  assert.notEqual(old.res.json.device_id, again.res.json.device_id);
  const headers = authOf(again.res.json);
  await phone.request({ path: "/phone/v1/hello?fresh=0", headers });
  await until(() => phone.idle.length === 2, 3000, "two idle ones");
  const before = phone.accepted();
  for (let i = 0; i < 10; i++) {
    const socket = phone.idle.pop();
    await phone.request({ path: "/phone/v1/hello?fresh=0", headers, socket });
    await sleep(100);
  }
  // One for each it took, none for the old pairing.
  assert.ok(phone.accepted() - before <= 10, `${phone.accepted() - before} dialed`);
  assert.ok(svc.dialer.isConnected(again.res.json.device_id));
});

test("a phone that took another port is found on it without a sweep", async (t) => {
  const { phone, svc, pair, identity } = await setup(t);
  const { res } = await pair();
  await svc.stop();
  await phone.close();
  const moved = await fakePhone({ fingerprint: identity.fingerprint });
  const again = makeService({ dataDir: path.dirname(svc.phoneDir), api: { sock: svc.apiSocket }, phonePort: moved.port, hosts: [], options: { ports: [phone.port, moved.port] } });
  again.dialerOpts.extraHosts = ["127.0.0.1"]; // known, but not swept
  t.after(async () => {
    await again.stop();
    await moved.close();
  });
  await again.start();
  assert.equal((await moved.request({ path: "/phone/v1/hello", headers: authOf(res.json) })).status, 200);
});

test("a phone is looked for at the address it had on the network we are on", () => {
  const { createDevices } = require("../src/phone/devices");
  const { createDialer } = require("../src/phone/dialer");
  const phoneDir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-phone-nets-"));
  const devices = createDevices({ phoneDir });
  const { id } = devices.pair("Pixel");
  devices.setAddress(id, "192.168.1.20", 47800, "192.168.1.0/24");
  devices.setAddress(id, "10.0.0.7", 47801, "10.0.0.0/24"); // at work, last
  const dialed = [];
  const { EventEmitter } = require("node:events");
  const dialer = createDialer({
    identity: {},
    devices: createDevices({ phoneDir }), // as after a restart
    httpServer: new EventEmitter(),
    feed: () => {},
    enumerate: () => [],
    interfaces: () => ({ wlan0: [{ family: "IPv4", address: "192.168.1.5", netmask: "255.255.255.0", internal: false }] }), // home
    net: {
      connect: (to) => {
        dialed.push(`${to.host}:${to.port}`);
        return Object.assign(new EventEmitter(), { destroy() {} });
      },
    },
  });
  dialer.start();
  dialer.stop();
  assert.deepEqual(dialed, ["192.168.1.20:47800", "192.168.1.20:47801", "192.168.1.20:47802", "192.168.1.20:47803"]);
});

test("last_ip is recorded and dialed first after a restart (no sweep needed)", async (t) => {
  const s = await setup(t);
  const { res } = await s.pair();
  const auth = authOf(res.json);
  await s.svc.stop();
  assert.equal(s.svc.status().devices[0].connected, false);
  // a new service with an EMPTY sweep list: only last_ip:port can find the phone
  const svc2 = makeService({ dataDir: s.dataDir, api: s.api, phonePort: s.phone.port, hosts: [], extraHosts: ["127.0.0.1"] });
  t.after(() => svc2.stop());
  const events = [];
  svc2.on("status", (e) => events.push(e));
  await svc2.start();
  const hello = await s.phone.request({ path: "/phone/v1/hello", headers: auth });
  assert.equal(hello.status, 200);
  await until(() => events.some((e) => e.type === "connected"), 3000, "connected via last_ip");
  assert.equal(svc2.status().devices[0].lastIp, "127.0.0.1");
});

test("a phone that appears later is found by the sweep on a network change", async (t) => {
  const api = await fakeApi();
  const dataDir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-phone-data-"));
  const identity = await require("../src/phone/identity").loadOrCreate({ phoneDir: path.join(dataDir, "phone") });
  const probe = net.createServer();
  await new Promise((r) => probe.listen(0, "127.0.0.1", r));
  const port = probe.address().port;
  await new Promise((r) => probe.close(r)); // a free port nobody listens on yet
  let ifaces = { wlan0: [{ address: "192.168.1.5", netmask: "255.255.255.0", family: "IPv4", internal: false }] };
  const svc = makeService({ dataDir, api, phonePort: port, interfaces: () => ifaces });
  svc.devices.pair("Pixel");
  await svc.start();
  await sleep(300); // initial sweep found nothing
  const phone = await new Promise(async (resolve) => {
    // start listening on that very port
    const idle = [];
    const server = net.createServer((raw) => {
      const c = tls.connect({ socket: raw, rejectUnauthorized: false, checkServerIdentity: () => undefined });
      c.on("error", () => {});
      c.once("secureConnect", () => idle.push(c));
    });
    server.listen(port, "127.0.0.1", () => resolve({ server, idle }));
  });
  t.after(async () => {
    await svc.stop();
    for (const c of phone.idle) c.destroy();
    await new Promise((r) => phone.server.close(r));
    await api.close();
  });
  await sleep(250);
  assert.equal(phone.idle.length, 0); // no trigger yet: sweeps are not periodic that fast
  ifaces = { wlan0: [{ address: "192.168.7.5", netmask: "255.255.255.0", family: "IPv4", internal: false }] };
  await until(() => phone.idle.length >= 1, 3000, "network-change sweep");
  assert.ok(identity.fingerprint);
});

test("revoke drops every socket and stops dialing", async (t) => {
  const s = await setup(t);
  const { res } = await s.pair();
  const { device_id } = res.json;
  await until(() => s.phone.idle.length === 2, 3000, "2 idle");
  const socks = [...s.phone.idle];
  const closed = socks.map((x) => new Promise((r) => x.once("close", r)));
  assert.equal(s.svc.revokeDevice(device_id), true);
  await Promise.all(closed);
  await sleep(100);
  const n = s.phone.accepted();
  await sleep(500);
  assert.equal(s.phone.accepted(), n, "no further dials");
  assert.deepEqual(s.svc.listDevices(), []);
  assert.equal(s.svc.dialer.snapshot().length, 0);
});

test("inbox: long-poll returns on sendToPhone, ack removes, survives restart, revoke clears", async (t) => {
  const s = await setup(t);
  const { res } = await s.pair();
  const auth = authOf(res.json);
  const { device_id } = res.json;

  // empty long-poll times out with []
  const t0 = Date.now();
  const empty = await s.phone.request({ path: "/phone/v1/inbox?wait=1", headers: auth });
  assert.deepEqual(empty.json, { items: [] });
  assert.ok(Date.now() - t0 >= 900);

  // a waiting long-poll wakes immediately on send
  const poll = s.phone.request({ path: "/phone/v1/inbox?wait=20", headers: auth });
  await sleep(150);
  const t1 = Date.now();
  assert.deepEqual(await s.svc.sendToPhone(device_id, "e1"), { queued: true });
  const got = await poll;
  assert.ok(Date.now() - t1 < 1000);
  assert.equal(got.json.items.length, 1);
  const item = got.json.items[0];
  assert.deepEqual({ ...item, id: undefined, queued_at: undefined }, { id: undefined, export_id: "e1", doc_id: "d1", title: "Moby Dick", format: "m4b", size_bytes: 4242, queued_at: undefined });
  assert.ok(!Number.isNaN(Date.parse(item.queued_at)));
  assert.ok(s.events.some((e) => e.type === "inbox" && e.deviceId === device_id && e.pending === 1));
  assert.equal(fs.statSync(path.join(s.dataDir, "phone", "inbox.json")).mode & 0o777, 0o600);

  // not acked yet: returns immediately again
  assert.equal((await s.phone.request({ path: "/phone/v1/inbox?wait=20", headers: auth })).json.items.length, 1);
  // bad ack bodies
  assert.equal((await s.phone.request({ method: "POST", path: "/phone/v1/inbox/ack", headers: auth, body: JSON.stringify({ ids: "x" }) })).status, 400);
  const ack = await s.phone.request({ method: "POST", path: "/phone/v1/inbox/ack", headers: auth, body: JSON.stringify({ ids: [item.id] }) });
  assert.equal(ack.status, 204);
  assert.deepEqual((await s.phone.request({ path: "/phone/v1/inbox?wait=0", headers: auth })).json, { items: [] });
  // unauthenticated inbox access
  assert.equal((await s.phone.request({ path: "/phone/v1/inbox?wait=0" })).status, 401);

  // validation
  await assert.rejects(s.svc.sendToPhone(device_id, "e2"), { code: "export_not_ready" });
  await assert.rejects(s.svc.sendToPhone(device_id, "nope"), { code: "export_not_found" });
  await assert.rejects(s.svc.sendToPhone(device_id, "synth1"), { code: "export_not_found" });
  await assert.rejects(s.svc.sendToPhone(device_id, "../x"), { code: "export_not_found" });
  await assert.rejects(s.svc.sendToPhone("nodevice", "e1"), { code: "device_not_found" });

  // persisted across a restart; revoke clears it
  await s.svc.sendToPhone(device_id, "e1");
  await s.svc.sendToPhone(device_id, "e1"); // duplicate is a no-op
  assert.equal(s.svc.inbox.list(device_id).length, 1);
  await s.svc.stop();
  const svc2 = makeService({ dataDir: s.dataDir, api: s.api, phonePort: s.phone.port });
  t.after(() => svc2.stop());
  assert.equal(svc2.inbox.list(device_id).length, 1);
  svc2.revokeDevice(device_id);
  assert.deepEqual(svc2.inbox.list(device_id), []);
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(s.dataDir, "phone", "inbox.json"), "utf8")), {});
});

test("stop() closes every dialed socket and timer promptly, even mid long-poll", async (t) => {
  const s = await setup(t);
  const { res } = await s.pair();
  const auth = authOf(res.json);
  await until(() => s.phone.idle.length === 2, 3000, "2 idle");
  const poll = s.phone.request({ path: "/phone/v1/inbox?wait=25", headers: auth }).catch(() => null);
  await sleep(150);
  const t0 = Date.now();
  await s.svc.stop();
  await until(() => s.phone.open() === 0, 2000, "all sockets closed");
  assert.ok(Date.now() - t0 < 2000);
  await poll;
  const n = s.phone.accepted();
  await sleep(300);
  assert.equal(s.phone.accepted(), n, "no dialing after stop");
  assert.equal(s.svc.running, false);
});

test("the desktop never listens: no listen() outside the fake phone and fake api", async (t) => {
  const listened = [];
  const orig = net.Server.prototype.listen;
  net.Server.prototype.listen = function (...a) {
    listened.push(this);
    return orig.apply(this, a);
  };
  t.after(() => {
    net.Server.prototype.listen = orig;
  });
  const s = await setup(t);
  const allowed = new Set([s.api.server, s.phone.server]);
  const { res } = await s.pair();
  await s.phone.request({ path: "/phone/v1/hello", headers: authOf(res.json) });
  await s.svc.sendToPhone(res.json.device_id, "e1");
  await until(() => s.phone.idle.length === 2, 3000, "pool");
  const stray = listened.filter((x) => !allowed.has(x));
  assert.equal(stray.length, 0, "unexpected listen()");
  assert.ok(listened.length >= 2);
  assert.equal(s.svc.server.server.listening, false);
});

test("allowlist: now-playing is PUT/DELETE/GET-able on exactly that path", () => {
  assert.ok(isAllowed("PUT", "/api/phone/now-playing"));
  assert.ok(isAllowed("DELETE", "/api/phone/now-playing"));
  assert.ok(!isAllowed("GET", "/api/phone/now-playing")); // the phone has no reason to read it
  assert.ok(!isAllowed("PUT", "/api/phone/now-playing/x"));
  assert.ok(!isAllowed("DELETE", "/api/phone/other"));
});

test("now-playing: proxied with the desktop's own device headers; a disconnect clears it", async (t) => {
  const s = await setup(t);
  await s.svc.start();
  const { res: paired } = await s.pair("Pixel 8");
  const auth = authOf(paired.json);
  const body = JSON.stringify({ doc_id: "d1", playing: true, position_ms: 1, speed: 1 });
  const r = await s.phone.request({ method: "PUT", path: "/api/phone/now-playing", headers: { ...auth, "content-type": "application/json", "content-length": String(Buffer.byteLength(body)), "x-kotoba-device-name": "spoofed", "x-kotoba-device-id": "spoofed" }, body });
  assert.equal(r.status, 200);
  const seen = s.api.seen.at(-1);
  assert.equal(seen.method, "PUT");
  assert.equal(seen.url, "/api/phone/now-playing");
  assert.equal(decodeURIComponent(seen.headers["x-kotoba-device-name"]), "Pixel 8");
  assert.equal(seen.headers["x-kotoba-device-id"], paired.json.device_id);
  assert.equal(JSON.parse(seen.body.toString()).doc_id, "d1");

  // Phone goes away -> the desktop DELETEs it, naming the device.
  assert.equal(s.svc.revokeDevice(paired.json.device_id), true);
  s.svc._emit({ type: "disconnected", deviceId: "dev-x" });
  await until(() => s.api.seen.some((x) => x.method === "DELETE" && x.url === "/api/phone/now-playing" && x.headers["x-kotoba-device-id"] === "dev-x"), 3000, "DELETE now-playing");
});

test("allowlist: Kotoba Connect routes", () => {
  assert.ok(isAllowed("GET", "/api/phone/remote"));
  assert.ok(!isAllowed("POST", "/api/phone/remote"));
  assert.ok(isAllowed("POST", "/api/desktop/command"));
  assert.ok(!isAllowed("GET", "/api/desktop/command"));
  assert.ok(isAllowed("GET", "/api/desktop/now-playing"));
  assert.ok(!isAllowed("PUT", "/api/desktop/now-playing"));
  assert.ok(!isAllowed("DELETE", "/api/desktop/now-playing"));
  assert.ok(!isAllowed("POST", "/api/phone/command"));
  assert.ok(!isAllowed("GET", "/api/phone/remote-status"));
});

test("SSE /api/phone/remote streams through the proxy unbuffered and survives past the idle timeout", async (t) => {
  // streamIdleMs 300 ms: the stream lives ~900 ms, so only the api's 100 ms
  // traffic (the 15 s ping in production vs the 120 s default) keeps it open.
  const s = await setup(t, { serviceOpts: { timeouts: { streamIdleMs: 300 } } });
  await s.svc.start();
  const { res: paired } = await s.pair("Pixel");
  const auth = authOf(paired.json);
  const sock = await until(() => s.phone.idle.shift(), 5000, "an idle pooled socket");
  const got = await new Promise((resolve, reject) => {
    const agent = new http.Agent({ keepAlive: false });
    agent.createConnection = () => sock;
    const t0 = Date.now();
    let text = "";
    let firstAt = null;
    const req = http.request({ agent, host: "kotoba-desktop", path: "/api/phone/remote", headers: auth }, (res) => {
      res.setEncoding("utf8");
      res.on("data", (c) => {
        if (firstAt === null) firstAt = Date.now() - t0;
        text += c;
        if (Date.now() - t0 > 900 && text.includes("event: command")) {
          resolve({ status: res.statusCode, type: res.headers["content-type"], text, firstAt });
          req.destroy();
        }
      });
      res.on("end", () => reject(new Error("stream ended early: " + text)));
    });
    req.on("error", (e) => text && e.code === "ECONNRESET" ? null : reject(e));
    req.end();
  });
  assert.equal(got.status, 200);
  assert.equal(got.type, "text/event-stream");
  assert.ok(got.text.startsWith("event: desktop_now_playing\ndata: null\n\n"), got.text);
  assert.ok(got.text.includes(": ping"));
  assert.ok(got.firstAt < 90, `first event should not wait for a buffer to fill (${got.firstAt} ms)`);
  assert.equal(s.api.seen.at(-1).url, "/api/phone/remote");
  assert.equal(decodeURIComponent(s.api.seen.at(-1).headers["x-kotoba-device-name"]), "Pixel");
  // phone hang-up propagates to the api so it can publish the disconnect
  await until(() => s.api.sseClosed.count === 1, 3000, "upstream closed");
});

test("a book's text goes compressed to a phone that asks for it, and only then (#354)", async (t) => {
  const s = await setup(t);
  const { res } = await s.pair();
  const auth = authOf(res.json);
  const ask = { ...auth, "accept-encoding": "gzip", "x-kotoba-accept-encoding": "gzip" };
  for (const p of ["/api/docs/d1/text", "/api/docs/d1/chunks"]) {
    const r = await s.phone.request({ path: p, headers: ask });
    assert.equal(r.headers["content-encoding"], "gzip");
    assert.equal(JSON.parse(zlib.gunzipSync(r.raw).toString()).chunks[0].length, 5000);
    assert.equal(s.api.seen.at(-1).headers["x-kotoba-accept-encoding"], undefined);
  }
  // A phone app from before this says "accept-encoding: gzip" (Dart's
  // HttpClient does on every request) but can't unpack it.
  const old = await s.phone.request({ path: "/api/docs/d1/text", headers: { ...auth, "accept-encoding": "gzip" } });
  assert.equal(old.headers["content-encoding"], undefined);
  assert.equal(old.json.ok, true);
  // Never audio.
  await s.phone.request({ path: "/api/docs/d1/audio/chunk-00001.opus", headers: ask });
  assert.equal(s.api.seen.at(-1).headers["accept-encoding"], "identity");
});
