// The phone request handler: an http.Server that NEVER listens. The dialer
// (dialer.js) connects out to the phone, wraps the socket as a TLS server
// with the cert from identity.js, and feeds it in with feed(socket)
// (`server.emit("connection", socket)`). It owns /phone/v1/pair, /hello and
// the inbox long-poll, and proxies an exact allowlist of /api/* routes to the
// api's unix socket, swapping the device's bearer for the per-launch api
// token (same header filtering as src/scheme.js). Everything else is 404.
// /pair is rate-limited per remote ip (token bucket 10/s, and 429 once an ip
// has failed 20 times on the live code; pairing.js).
// Custom server events for the dialer: "kotoba:authed" (socket, deviceId).
// See docs/phone-companion-plan.md (v2 transport). No `electron` import.
"use strict";

const { connectOpts } = require("../endpoint");

const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { Transform } = require("node:stream");
const { pipeline } = require("node:stream");

const { buildUpstreamRequest, responseHeadersToForward } = require("../scheme");

const MAX_INBOX_WAIT_S = 25;
const MAX_UPLOAD_BYTES = 1024 * 1024 * 1024; // 1 GiB
const MAX_JSON_BYTES = 16 * 1024;
const PRE_AUTH_IDLE_MS = 30 * 1000; // idle limit until a request authenticates
const STREAM_IDLE_MS = 120 * 1000; // idle (not total) limit while an authed request runs
const PAIR_DEADLINE_MS = 10 * 1000; // total time for /phone/v1/pair
const PAIR_RATE_PER_SEC = 10;

const ID = "[A-Za-z0-9_-]{1,128}";
// The only api routes a phone may reach. Anything else is a 404.
const EXPORT_START_RE = new RegExp(`^/api/docs/(${ID})/exports$`);
const DELIVERED_RE = new RegExp(`^/api/exports/(${ID})/delivered$`);
const DOC_SETTINGS_RE = new RegExp(`^/api/docs/(${ID})/settings$`);
const SAMPLE_RE = new RegExp(`^/phone/v1/voice-samples/(${ID})/(${ID})\\.opus$`);
/** @type {[string, RegExp][]} */
const ALLOWLIST = [
  ["GET", /^\/api\/health$/],
  ["GET", /^\/api\/docs$/],
  ["GET", new RegExp(`^/api/docs/${ID}$`)],
  ["GET", new RegExp(`^/api/docs/${ID}/cover$`)],
  ["POST", /^\/api\/docs$/],
  ["GET", new RegExp(`^/api/docs/${ID}/exports$`)],
  ["POST", new RegExp(`^/api/docs/${ID}/exports$`)],
  ["GET", new RegExp(`^/api/jobs/${ID}$`)],
  ["POST", new RegExp(`^/api/exports/${ID}/cancel$`)],
  ["GET", new RegExp(`^/api/exports/${ID}/download$`)],
  ["GET", new RegExp(`^/api/exports/${ID}/timeline$`)],
  ["POST", new RegExp(`^/api/exports/${ID}/delivered$`)],
  ["PUT", new RegExp(`^/api/docs/${ID}/position$`)],
  ["GET", /^\/api\/engines$/],
  // "Playing on your phone": what the phone is playing, shown in the desktop UI.
  ["PUT", /^\/api\/phone\/now-playing$/],
  ["DELETE", /^\/api\/phone\/now-playing$/],
  // Kotoba Connect: the desktop's playback state, commands to the desktop
  // player, and the long-lived SSE stream the phone reads its commands from
  // (the api pings every 15 s, well inside STREAM_IDLE_MS). Those pings also
  // keep STREAM_IDLE_MS and TCP keepalive from noticing a vanished phone:
  // the dialer's liveness check does (src/phone/liveness.js, #257).
  ["GET", /^\/api\/desktop\/now-playing$/],
  ["POST", /^\/api\/desktop\/command$/],
  ["GET", /^\/api\/phone\/remote$/],
  // The player settings the phone syncs, and nothing else: both directions
  // are filtered to PHONE_SETTINGS (proxySettings), so a phone can't move
  // the library folder or change any other desktop setting, nor read them.
  ["GET", /^\/api\/settings$/],
  ["PUT", /^\/api\/settings$/],
  // Streaming playback (chunk audio while the book is still synthesizing).
  // `durations` has no dot so it can never match the chunk-audio route.
  ["GET", new RegExp(`^/api/docs/${ID}/chunks$`)],
  // Book structure (chapters, exact sentence ranges) for the read-along view.
  ["GET", new RegExp(`^/api/docs/${ID}/text$`)],
  // A book's pictures (content-hashed basename; the strict name keeps `..`,
  // slashes and odd extensions out).
  ["GET", new RegExp(`^/api/docs/${ID}/images/[A-Za-z0-9_-]{1,128}\\.(?:jpg|jpeg|png|gif|webp)$`)],
  ["GET", new RegExp(`^/api/docs/${ID}/audio/durations$`)],
  ["GET", new RegExp(`^/api/docs/${ID}/synthesis$`)],
  ["GET", new RegExp(`^/api/docs/${ID}/audio/${ID}\\.(?:opus|webm|json)$`)],
  ["POST", new RegExp(`^/api/docs/${ID}/synthesis/priority$`)],
  // ...and its end: the phone stopped listening, so the computer goes back
  // to its queue instead of keeping the book first (#346).
  ["POST", new RegExp(`^/api/docs/${ID}/synthesis/pause$`)],
  // Progressive download: many chunks (audio + word timings) per request.
  ["POST", new RegExp(`^/api/docs/${ID}/audio/bundle$`)],
  // Progressive download: synthesize the whole book in the background
  // (idempotent enqueue; no body, no reordering of other books).
  ["POST", new RegExp(`^/api/docs/${ID}/synthesis/all$`)],
  // ...and its undo, when the phone deletes that download.
  ["DELETE", new RegExp(`^/api/docs/${ID}/synthesis/all$`)],
  // The desktop's preparation queue, read-only: the phone's Downloads tab
  // shows what the computer is still preparing (no reordering from here).
  ["GET", /^\/api\/generation$/],
  // Bookmarks and notes: the phone syncs its offline copy (list changes since,
  // create/update by id, soft delete).
  ["GET", /^\/api\/bookmarks$/],
  // The phone's Prepare sheet: the voice models and their state (read-only;
  // the phone can't turn one on or download it), a voice's short sample
  // (made once on the computer, then cached), and the book's voice. The
  // settings PATCH is cut down to PHONE_DOC_SETTINGS (proxyDocSettings):
  // the voice, "finished" and "learning", no other per-book setting.
  ["GET", /^\/api\/models$/],
  ["GET", new RegExp(`^/api/engines/${ID}/voices/${ID}/preview\\.opus$`)],
  ["PATCH", DOC_SETTINGS_RE],
  // The Library's book menu, the same as the desktop card's: edit a book's
  // details, re-extract its text, move it to the Trash (soft delete, undone
  // from the desktop's Trash for 7 days), and Prepare / Prepare next /
  // Remove from queue.
  ["PATCH", new RegExp(`^/api/docs/${ID}/details$`)],
  ["POST", new RegExp(`^/api/docs/${ID}/reextract$`)],
  ["DELETE", new RegExp(`^/api/docs/${ID}$`)],
  ["POST", /^\/api\/generation\/queue$/],
  ["POST", /^\/api\/generation\/queue\/batch$/],
  ["DELETE", new RegExp(`^/api/generation/queue/${ID}$`)],
  // Collections (shelves): make, rename and remove them, and put books on
  // and off them. Reordering stays on the desktop.
  ["GET", /^\/api\/collections$/],
  ["POST", /^\/api\/collections$/],
  ["PATCH", new RegExp(`^/api/collections/${ID}$`)],
  ["DELETE", new RegExp(`^/api/collections/${ID}$`)],
  ["PUT", new RegExp(`^/api/collections/${ID}/items/${ID}$`)],
  ["DELETE", new RegExp(`^/api/collections/${ID}/items/${ID}$`)],
  ["POST", new RegExp(`^/api/docs/${ID}/bookmarks$`)],
  ["DELETE", new RegExp(`^/api/bookmarks/${ID}$`)],
  // Language learning: a book's translation and words, looking a word up,
  // hearing it, and the word list. Also adding a book to learn with: what
  // stands beside it (another book, or a machine translation), matching it
  // again, which models that needs and how big they are, and getting the
  // dictionary for a language. Correcting matches, removing a dictionary and
  // managing the models stay on the desktop.
  ["GET", new RegExp(`^/api/docs/${ID}/reference$`)],
  ["PUT", new RegExp(`^/api/docs/${ID}/reference$`)],
  ["DELETE", new RegExp(`^/api/docs/${ID}/reference$`)],
  ["POST", new RegExp(`^/api/docs/${ID}/reference/retry$`)],
  ["GET", /^\/api\/learning\/models$/],
  ["GET", /^\/api\/learning\/dictionaries$/],
  ["GET", /^\/api\/learning\/dictionaries\/[a-z]{2,3}$/],
  ["PUT", /^\/api\/learning\/dictionaries\/[a-z]{2,3}\/[a-z]{2,3}$/],
  ["GET", new RegExp(`^/api/docs/${ID}/reference/text$`)],
  ["GET", new RegExp(`^/api/docs/${ID}/words$`)],
  ["GET", /^\/api\/words$/],
  ["GET", /^\/api\/words\/lookup$/],
  ["POST", /^\/api\/words\/in-sentence$/],
  ["PUT", /^\/api\/words\/[a-z]{2,3}\/(?!\.{1,2}$)[^/]{1,1800}$/],
  ["GET", /^\/api\/learning\/say$/],
  // Listening stats: the phone syncs its offline sessions (upsert by uuid).
  ["POST", /^\/api\/stats\/sessions$/],
];

// The big JSON answers, sent compressed to a phone that asks for it (a long
// novel's text is 14 MB, 2 MB as gzip; #354). It asks with a header of its
// own: Dart's HttpClient puts "accept-encoding: gzip" on every request, also
// in the phone apps from before this, which can't unpack an answer.
const ACCEPT_HEADER = "x-kotoba-accept-encoding";
const COMPRESSED_RE = new RegExp(`^/api/docs/${ID}/(?:text|chunks|words|reference/text|audio/durations)$`);

// The settings a phone may read and write through /api/settings.
const PHONE_SETTINGS = ["auto_rewind", "skip_back_s", "skip_forward_s", "start_at_body", "languages_read"];
// ... and those it may only read.
const PHONE_READ_SETTINGS = ["languages_learning"];

// The per-book settings a phone may change (PATCH /api/docs/{id}/settings):
// the voice model and voice (the Prepare sheet), "Mark as finished" and
// "Add to Learning" (the Library's book menu). `ephemeral` only as false: a
// phone can keep a book that "Listen only" would delete, not mark one so.
const PHONE_DOC_SETTINGS = ["engine_id", "voice_id", "finished", "learning", "ephemeral"];

function pickDocSettings(obj) {
  const out = {};
  if (obj && typeof obj === "object" && !Array.isArray(obj)) {
    for (const k of ["engine_id", "voice_id"]) if (typeof obj[k] === "string" && /^[A-Za-z0-9_-]{1,128}$/.test(obj[k])) out[k] = obj[k];
    for (const k of ["finished", "learning"]) if (typeof obj[k] === "boolean") out[k] = obj[k];
    if (obj.ephemeral === false) out.ephemeral = false;
  }
  return out;
}

function pickPhoneSettings(obj, names = PHONE_SETTINGS) {
  const out = {};
  if (obj && typeof obj === "object" && !Array.isArray(obj)) {
    for (const k of names) if (Object.hasOwn(obj, k)) out[k] = obj[k];
  }
  return out;
}

function isAllowed(method, pathname) {
  return ALLOWLIST.some(([m, re]) => m === method && re.test(pathname));
}

function sendJson(res, status, body, extra = {}) {
  const data = JSON.stringify(body);
  res.writeHead(status, { "content-type": "application/json", "content-length": Buffer.byteLength(data), ...extra });
  res.end(data);
}

// Reads a small JSON body; resolves the parsed value or null when it's too
// big / not JSON.
function readJson(req) {
  return new Promise((resolve) => {
    const chunks = [];
    let size = 0;
    req.on("data", (c) => {
      size += c.length;
      if (size > MAX_JSON_BYTES) {
        resolve(null);
        req.destroy();
      } else chunks.push(c);
    });
    req.on("end", () => {
      try {
        resolve(JSON.parse(Buffer.concat(chunks).toString("utf8")));
      } catch {
        resolve(null);
      }
    });
    req.on("error", () => resolve(null));
  });
}

// Errors with code "TOO_BIG" once more than `limit` bytes went through.
function byteLimit(limit) {
  let seen = 0;
  return new Transform({
    transform(chunk, _enc, cb) {
      seen += chunk.length;
      if (seen > limit) {
        return cb(Object.assign(new Error("upload too large"), { code: "TOO_BIG" }));
      }
      cb(null, chunk);
    },
  });
}

// Per-remote-ip token buckets for /pair (a global bucket would let one LAN
// host starve a real pairing). Bounded: at MAX_BUCKETS tracked ips the map is
// reset (a refill for everyone beats refusing the real phone; /pair is also
// limited per ip by the code's failure count, see pairing.js).
const MAX_BUCKETS = 1024;
function perIpLimiter(rate, now = Date.now) {
  const buckets = new Map(); // ip -> allow()
  return {
    allow(ip) {
      let b = buckets.get(ip);
      if (!b) {
        if (buckets.size >= MAX_BUCKETS) buckets.clear();
        b = tokenBucket(rate, now);
        buckets.set(ip, b);
      }
      return b();
    },
    clear: () => buckets.clear(),
  };
}

// Token bucket: `rate` tokens/s, burst of `rate`.
function tokenBucket(rate, now = Date.now) {
  let tokens = rate;
  let last = now();
  return () => {
    const t = now();
    tokens = Math.min(rate, tokens + ((t - last) / 1000) * rate);
    last = t;
    if (tokens < 1) return false;
    tokens -= 1;
    return true;
  };
}

// A fresh api connection per request (a unix socket: next to free). Node's
// default agent keeps idle ones for 5 s, the api's uvicorn closes them after
// 5 s, and a request sent on one just as it closed failed with "read
// ECONNRESET" (a 502 for the phone; seen in a stress test).
const API_AGENT = new http.Agent({ keepAlive: false });

function createPhoneServer({ identity, devices, pairing, password = null, inbox, exportWatch = null, desktopName, appVersion, apiSocket, apiToken, emit = /** @type {(event: Record<string, any>) => void} */ (() => {}), httpRequest = http.request, timeouts = /** @type {Record<string, number>} */ ({}), samplesDirs = [], onForget = /** @type {(deviceId: string) => void} */ (() => {}) }) {
  const preAuthIdleMs = timeouts.preAuthIdleMs ?? PRE_AUTH_IDLE_MS;
  const streamIdleMs = timeouts.streamIdleMs ?? STREAM_IDLE_MS;
  const pairDeadlineMs = timeouts.pairDeadlineMs ?? PAIR_DEADLINE_MS;
  const maxWaitS = timeouts.maxInboxWaitS ?? MAX_INBOX_WAIT_S;
  const pairLimiter = perIpLimiter(PAIR_RATE_PER_SEC);
  const sockets = new Set(); // every secured socket fed in
  const socketDevice = new Map(); // socket -> device id of the last request on it
  const unauthorized = (res) => sendJson(res, 401, { detail: "Unauthorized" }, { connection: "close" });

  // Never listens: sockets come from the dialer via feed(). Uploads can take
  // minutes, so no total request timeout; per-socket idle limits instead
  // (pre-auth below, then streamIdleMs once a request authenticates).
  const server = http.createServer((req, res) => {
    onRequest(req, res).catch(() => {
      if (!res.headersSent) sendJson(res, 500, { detail: "Internal error" });
      else res.destroy();
    });
  });
  server.requestTimeout = 0;
  server.timeout = 0;
  server.keepAliveTimeout = 60 * 1000;

  function authenticate(req) {
    const device = devices.verify(req.headers.authorization);
    if (device) {
      socketDevice.set(req.socket, device.id);
      // Authenticated: slow-but-progressing big transfers are fine; only a stall kills it.
      req.socket.setTimeout(streamIdleMs);
      server.emit("kotoba:authed", req.socket, device.id);
    } else {
      // Not (yet) a known caller: a short leash, and the answer closes the socket.
      req.socket.setTimeout(preAuthIdleMs, () => req.socket.destroy());
    }
    return device;
  }

  async function handlePair(req, res) {
    if (req.method !== "POST") return sendJson(res, 404, { detail: "Not found" });
    const ip = req.socket.remoteAddress || "";
    // 429 for an ip that burst its bucket or burned its failures on this code.
    if (pairing.blocked(ip) || !pairLimiter.allow(ip)) {
      res.writeHead(429, { "content-type": "application/json", "retry-after": "1", connection: "close" });
      return res.end(JSON.stringify({ detail: "Too many pairing attempts" }));
    }
    req.socket.setTimeout(preAuthIdleMs, () => req.socket.destroy());
    // Tiny request: bound its total time, not just its idle time.
    const deadline = setTimeout(() => req.socket.destroy(), pairDeadlineMs);
    res.on("close", () => clearTimeout(deadline));
    const body = await readJson(req);
    if (!body || typeof body.code !== "string" || !pairing.attempt(body.code, ip)) {
      return sendJson(res, 401, { detail: "Invalid or expired pairing code" }, { connection: "close" });
    }
    admit(req, res, body);
  }

  // Pairs the phone that sent `body`, and tells it its secret.
  function admit(req, res, body) {
    const deviceName = typeof body.device_name === "string" && body.device_name.trim() ? body.device_name.trim() : "Phone";
    // A phone that pairs again says which one it was, so that it isn't listed
    // twice.
    const former = typeof body.replaces === "string" ? devices.verify(`Bearer ${body.replaces}`) : null;
    const { id, secret } = devices.pair(deviceName);
    socketDevice.set(req.socket, id);
    req.socket.setTimeout(streamIdleMs);
    sendJson(res, 200, { device_id: id, device_secret: secret, desktop_id: identity.desktopId, desktop_name: desktopName, app_version: appVersion });
    server.emit("kotoba:authed", req.socket, id);
    const rec = devices.list().find((d) => d.id === id);
    const ms = (v) => (v ? Date.parse(v) : null);
    emit({ type: "paired", device: { id, name: deviceName, pairedAt: rec ? ms(rec.paired_at) : Date.now(), lastSeenAt: rec ? ms(rec.last_seen_at) : null, connected: false } });
    if (former) onForget(former.id);
  }

  // Signing in on an always-on server (password.js): what pairing by code is
  // on the desktop app. 404 there, like any route a phone can't reach.
  async function handleLogin(req, res) {
    if (!password || req.method !== "POST") return sendJson(res, 404, { detail: "Not found" }, { connection: "close" });
    const ip = req.socket.remoteAddress || "";
    req.socket.setTimeout(preAuthIdleMs, () => req.socket.destroy());
    const deadline = setTimeout(() => req.socket.destroy(), pairDeadlineMs);
    res.on("close", () => clearTimeout(deadline));
    const body = await readJson(req);
    const said = await password.check(body?.password, ip);
    if (said === "ok") return admit(req, res, body);
    if (said === "unset") return sendJson(res, 409, { detail: "This server has no password yet" }, { connection: "close" });
    if (said === "blocked") return sendJson(res, 429, { detail: "Too many wrong passwords" }, { connection: "close" });
    sendJson(res, 401, { detail: "Wrong password" }, { connection: "close" });
  }

  // Who we are, for a phone that is about to sign in.
  function handleServer(req, res) {
    req.socket.setTimeout(preAuthIdleMs, () => req.socket.destroy());
    if (!password || req.method !== "GET") return sendJson(res, 404, { detail: "Not found" }, { connection: "close" });
    sendJson(res, 200, { desktop_id: identity.desktopId, desktop_name: desktopName, app_version: appVersion }, { connection: "close" });
  }

  async function handleInboxPoll(req, res, device, url) {
    const raw = Number(url.searchParams.get("wait") || 0);
    const secs = Number.isFinite(raw) ? Math.min(Math.max(raw, 0), maxWaitS) : 0;
    const { promise, cancel } = inbox.wait(device.id, secs * 1000);
    res.on("close", cancel); // phone hung up: free the waiter
    const items = await promise;
    if (res.destroyed || res.writableEnded) return;
    sendJson(res, 200, { items });
  }

  async function handleInboxAck(req, res, device) {
    const body = await readJson(req);
    if (!body || !Array.isArray(body.ids) || body.ids.length > 1000 || !body.ids.every((i) => typeof i === "string")) {
      return sendJson(res, 400, { detail: "Bad request" });
    }
    inbox.ack(device.id, body.ids);
    emit({ type: "inbox", deviceId: device.id, pending: inbox.pending(device.id) });
    res.writeHead(204);
    res.end();
  }

  function proxy(req, res, url, device) {
    const declared = Number(req.headers["content-length"]);
    const hasBody = req.method === "POST" || req.method === "PUT";
    if (hasBody && declared > MAX_UPLOAD_BYTES) {
      res.writeHead(413, { "content-type": "application/json", connection: "close" });
      res.end(JSON.stringify({ detail: "Upload too large" }));
      return;
    }
    // With several paired phones the api's `delivered` (which may delete the PC
    // copy) waits until every phone the file was queued to has confirmed.
    const deliveredM = exportWatch && req.method === "POST" ? DELIVERED_RE.exec(url.pathname) : null;
    if (deliveredM && !exportWatch.noteDelivered(device.id, deliveredM[1])) {
      req.resume();
      res.writeHead(204);
      res.end();
      return;
    }
    const headers = buildUpstreamRequest(req.headers, apiToken);
    // Who is calling: set by us (never trusted from the phone) so the api can
    // label "Playing on <phone>" and clear only that phone's state.
    delete headers["x-kotoba-device-name"];
    delete headers["x-kotoba-device-id"];
    if (device.name) headers["x-kotoba-device-name"] = encodeURIComponent(String(device.name));
    headers["x-kotoba-device-id"] = device.id;
    const gzip = req.method === "GET" && headers[ACCEPT_HEADER] === "gzip" && COMPRESSED_RE.test(url.pathname);
    delete headers[ACCEPT_HEADER];
    if (gzip) headers["accept-encoding"] = "gzip";
    if (hasBody) {
      if (Number.isFinite(declared)) headers["content-length"] = String(declared);
      else headers["transfer-encoding"] = "chunked";
    }
    let tooBig = false;
    const upstream = httpRequest({ ...connectOpts(apiSocket), method: req.method, path: url.pathname + url.search, headers, agent: API_AGENT });
    upstream.on("error", (err) => {
      if (tooBig) return; // the byte-limit path answers 413
      if (res.headersSent) return res.destroy();
      sendJson(res, 502, { detail: `Kotoba api unreachable: ${err.message}` });
    });
    const exportDoc = exportWatch && req.method === "POST" ? EXPORT_START_RE.exec(url.pathname) : null;
    upstream.on("response", (up) => {
      const out = Object.fromEntries(responseHeadersToForward(up.headers));
      if (gzip && up.headers["content-encoding"]) out["content-encoding"] = up.headers["content-encoding"];
      res.writeHead(up.statusCode, out);
      res.flushHeaders(); // SSE: the phone sees the stream open before the first event
      if (exportDoc && up.statusCode >= 200 && up.statusCode < 300) {
        // Peek (tee) at this one small JSON body; it is still streamed through.
        const chunks = [];
        let size = 0;
        up.on("data", (c) => {
          size += c.length;
          if (size <= MAX_JSON_BYTES) chunks.push(c);
        });
        up.on("end", () => {
          if (size > MAX_JSON_BYTES) return;
          try {
            const body = JSON.parse(Buffer.concat(chunks).toString("utf8"));
            if (body && typeof body.job_id === "string" && /^[A-Za-z0-9_-]{1,128}$/.test(body.job_id)) exportWatch.add(device.id, body.job_id, exportDoc[1]);
          } catch {}
        });
      }
      pipeline(up, res, () => {});
    });
    // Phone went away mid-download/upload: stop the upstream work too.
    res.on("close", () => {
      if (!res.writableFinished) upstream.destroy();
    });
    if (hasBody) {
      pipeline(req, byteLimit(MAX_UPLOAD_BYTES), upstream, (err) => {
        if (err && err.code === "TOO_BIG" && !res.headersSent) {
          tooBig = true;
          sendJson(res, 413, { detail: "Upload too large" });
        }
      });
    } else {
      req.resume();
      upstream.end();
    }
  }

  // GET/PUT /api/settings: a small JSON body each way, both cut down to
  // PHONE_SETTINGS. Buffered (not streamed) so the response can be filtered.
  async function proxySettings(req, res, device) {
    let body = null;
    if (req.method === "PUT") {
      const parsed = await readJson(req);
      if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return sendJson(res, 400, { detail: "Bad request" });
      body = Buffer.from(JSON.stringify(pickPhoneSettings(parsed)));
    } else {
      req.resume();
    }
    const headers = buildUpstreamRequest(req.headers, apiToken);
    delete headers["x-kotoba-device-name"];
    delete headers["x-kotoba-device-id"];
    headers["x-kotoba-device-id"] = device.id;
    delete headers["transfer-encoding"];
    if (body) {
      headers["content-type"] = "application/json";
      headers["content-length"] = String(body.length);
    } else delete headers["content-length"];
    const upstream = httpRequest({ ...connectOpts(apiSocket), method: req.method, path: "/api/settings", headers, agent: API_AGENT });
    upstream.on("error", (err) => {
      if (!res.headersSent) sendJson(res, 502, { detail: `Kotoba api unreachable: ${err.message}` });
    });
    upstream.on("response", (up) => {
      const chunks = [];
      let size = 0;
      up.on("data", (c) => {
        size += c.length;
        if (size <= MAX_JSON_BYTES * 4) chunks.push(c);
      });
      up.on("end", () => {
        let parsed = null;
        try {
          parsed = size <= MAX_JSON_BYTES * 4 ? JSON.parse(Buffer.concat(chunks).toString("utf8")) : null;
        } catch {}
        if (up.statusCode >= 200 && up.statusCode < 300) {
          if (parsed === null) return sendJson(res, 502, { detail: "Bad settings response" });
          return sendJson(res, up.statusCode, pickPhoneSettings(parsed, [...PHONE_SETTINGS, ...PHONE_READ_SETTINGS]));
        }
        // Errors (422 etc.) only name fields the phone sent, so pass them on.
        sendJson(res, up.statusCode, parsed ?? { detail: "Settings request failed" });
      });
      up.on("error", () => res.destroy());
    });
    upstream.end(body || undefined);
  }

  // GET /phone/v1/voice-samples/{engine}/{voice}.opus: the clip shipped with
  // the app for that voice (the desktop Prepare dialog plays the same ones),
  // read from disk: no engine has to make it. 404 for a voice with none
  // (a mix of the user's own); the phone then asks the engine for one.
  function serveSample(req, res, pathname) {
    req.resume();
    const [, engine, voice] = SAMPLE_RE.exec(pathname);
    const file = samplesDirs.map((d) => path.join(d, engine, `${voice}.opus`)).find((f) => {
      try {
        return fs.statSync(f).isFile();
      } catch {
        return false;
      }
    });
    if (!file) return sendJson(res, 404, { detail: "No sample" });
    const size = fs.statSync(file).size;
    res.writeHead(200, { "content-type": "audio/ogg", "content-length": size, "cache-control": "public, max-age=86400" });
    pipeline(fs.createReadStream(file), res, () => {});
  }

  // PATCH /api/docs/{id}/settings: only PHONE_DOC_SETTINGS (voice, finished)
  // go through; anything else in the body is dropped.
  async function proxyDocSettings(req, res, url, device) {
    const parsed = await readJson(req);
    const body = pickDocSettings(parsed);
    if (Object.keys(body).length === 0) return sendJson(res, 400, { detail: "Bad request" });
    const data = Buffer.from(JSON.stringify(body));
    const headers = buildUpstreamRequest(req.headers, apiToken);
    delete headers["x-kotoba-device-name"];
    delete headers["x-kotoba-device-id"];
    delete headers["transfer-encoding"];
    headers["x-kotoba-device-id"] = device.id;
    headers["content-type"] = "application/json";
    headers["content-length"] = String(data.length);
    const upstream = httpRequest({ ...connectOpts(apiSocket), method: "PATCH", path: url.pathname, headers, agent: API_AGENT });
    upstream.on("error", (err) => {
      if (res.headersSent) return res.destroy();
      sendJson(res, 502, { detail: `Kotoba api unreachable: ${err.message}` });
    });
    upstream.on("response", (up) => {
      res.writeHead(up.statusCode, Object.fromEntries(responseHeadersToForward(up.headers)));
      pipeline(up, res, () => {});
    });
    upstream.end(data);
  }

  async function onRequest(req, res) {
    let url;
    try {
      url = new URL(req.url, "https://phone.invalid");
    } catch {
      return sendJson(res, 400, { detail: "Bad request" });
    }
    const { pathname } = url;
    if (pathname === "/phone/v1/pair") return handlePair(req, res);
    if (pathname === "/phone/v1/login") return handleLogin(req, res);
    if (pathname === "/phone/v1/server") return handleServer(req, res);

    const device = authenticate(req);
    if (!device) return unauthorized(res);

    if (pathname === "/phone/v1/hello" && req.method === "GET") {
      devices.touch(device.id);
      return sendJson(res, 200, { desktop_id: identity.desktopId, desktop_name: desktopName, api_version: 1, app_version: appVersion });
    }
    // The phone forgets this computer: so do we.
    if (pathname === "/phone/v1/device" && req.method === "DELETE") {
      res.on("close", () => onForget(device.id));
      res.writeHead(204, { connection: "close" });
      return res.end();
    }
    if (pathname === "/phone/v1/inbox" && req.method === "GET") return handleInboxPoll(req, res, device, url);
    if (pathname === "/phone/v1/inbox/ack" && req.method === "POST") return handleInboxAck(req, res, device);
    if (pathname === "/phone/v1/exports/running" && req.method === "GET") return sendJson(res, 200, { exports: exportWatch ? exportWatch.list(device.id) : [] });
    if (req.method === "GET" && SAMPLE_RE.test(pathname)) return serveSample(req, res, pathname);
    if (!isAllowed(req.method, pathname)) return sendJson(res, 404, { detail: "Not found" });
    if (pathname === "/api/settings") return proxySettings(req, res, device);
    if (req.method === "PATCH" && DOC_SETTINGS_RE.test(pathname)) return proxyDocSettings(req, res, url, device);
    proxy(req, res, url, device);
  }

  // Hands a secured (TLS-server) socket to the HTTP layer.
  function feed(socket) {
    sockets.add(socket);
    socket.on("close", () => {
      sockets.delete(socket);
      socketDevice.delete(socket);
    });
    server.emit("connection", socket);
  }

  function destroyDeviceSockets(id) {
    for (const [socket, deviceId] of socketDevice) if (deviceId === id) socket.destroy();
  }

  function close() {
    for (const s of sockets) s.destroy();
    sockets.clear();
    socketDevice.clear();
    server.closeAllConnections();
  }

  return { server, feed, close, destroyDeviceSockets };
}

module.exports = { createPhoneServer, isAllowed, tokenBucket, pickPhoneSettings, PHONE_SETTINGS, pickDocSettings, PHONE_DOC_SETTINGS, ALLOWLIST, MAX_UPLOAD_BYTES };
