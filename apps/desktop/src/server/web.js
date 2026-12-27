// The web interface of an always-on server (issue #166), for any browser on
// the home network: the same page the desktop app shows, behind a login. The
// desktop app doesn't use this; it opens no port (ADR 30).
//
//   /api/*     the api, for a browser that is signed in (never the routes
//              that take a file path, or stop the api)
//   /server/*  this file's own routes and the ones it is given (admin.js)
//   the rest   the web build; index.html says in a <meta> which of the page's
//              three faces to show (apps/web/src/lib/server.ts)
//
// Signing in takes the server's password (../phone/password.js) and gives the
// browser a cookie with a secret of its own. As with phones, only private
// addresses are served. A reverse proxy adds HTTPS: it has to be told about
// (`publicUrl`, `trustedProxies`). No `electron` import.
"use strict";

const crypto = require("node:crypto");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { pipeline } = require("node:stream");

const { connectOpts } = require("../endpoint");
const { isPrivate } = require("../phone/listener");
const { APP_CSP, buildUpstreamRequest, cacheControlFor, chooseStaticFile, contentTypeFor, isMainOnly } = require("../scheme");

const DEFAULT_WEB_PORT = 4780;
const COOKIE = "kotoba_session";
const SESSION_DAYS = 90; // without being used
const DAY_MS = 24 * 3600 * 1000;
const TOUCH_EVERY_MS = 10 * 60 * 1000;
const MAX_JSON = 1024 * 1024;
const MAX_CODE_TRIES = 10;
const CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"; // 32, without I O 0 1

const HOP_BY_HOP = new Set(["connection", "keep-alive", "proxy-authenticate", "proxy-connection", "te", "trailer", "transfer-encoding", "upgrade", "set-cookie", "server", "date"]);

const plainIp = (ip) => String(ip || "").replace(/^::ffff:/, "");

/** An error with the HTTP status to answer it with. */
const httpError = (status, message) => Object.assign(new Error(message), { status });

function sendJson(res, status, body, headers = {}) {
  const data = Buffer.from(JSON.stringify(body));
  res.writeHead(status, { "content-type": "application/json", "content-length": data.length, "cache-control": "no-store", ...headers });
  res.end(data);
}

async function readJson(req) {
  let size = 0;
  const parts = [];
  for await (const part of req) {
    size += part.length;
    if (size > MAX_JSON) throw httpError(413, "Too much data.");
    parts.push(part);
  }
  try {
    const value = parts.length ? JSON.parse(Buffer.concat(parts).toString("utf8")) : {};
    if (value && typeof value === "object" && !Array.isArray(value)) return value;
  } catch {}
  throw httpError(400, "That isn't valid JSON.");
}

function readCookie(header, name) {
  for (const part of String(header || "").split(";")) {
    const at = part.indexOf("=");
    if (at > 0 && part.slice(0, at).trim() === name) return part.slice(at + 1).trim();
  }
  return null;
}

// "Firefox on Linux", to tell the browsers apart in the list.
function browserName(userAgent) {
  const ua = String(userAgent || "");
  const browser = [["Edg", "Edge"], ["OPR", "Opera"], ["Firefox", "Firefox"], ["Chrome", "Chrome"], ["Safari", "Safari"]].find(([k]) => ua.includes(k));
  const system = [["Android", "Android"], ["iPhone", "iPhone"], ["iPad", "iPad"], ["Windows", "Windows"], ["Mac OS", "Mac"], ["CrOS", "ChromeOS"], ["Linux", "Linux"]].find(([k]) => ua.includes(k));
  return `${browser ? browser[1] : "Browser"}${system ? ` on ${system[1]}` : ""}`;
}

function newCode() {
  const chars = [...crypto.randomBytes(8)].map((b) => CODE_ALPHABET[b % 32]).join("");
  return `${chars.slice(0, 4)}-${chars.slice(4)}`;
}

const sameText = (a, b) => {
  const hash = (s) => crypto.createHash("sha256").update(s).digest();
  return crypto.timingSafeEqual(hash(a), hash(b));
};

/**
 * @param {{
 *   password: any, sessions: any, distDir: string, apiSocket: any, apiToken?: string, name: string,
 *   routes?: Record<string, (ctx: any) => any>, publicUrl?: string, trustedProxies?: string[],
 *   emit?: (event: Record<string, any>) => void, onSignIn?: (body: any) => void, now?: () => number,
 * }} options
 *   password: ../phone/password.js; sessions: ../phone/devices.js, on a folder of its own;
 *   routes: "GET /server/backups" or, with one variable part, "DELETE /server/phones/*".
 */
function createWeb({ password, sessions, distDir, apiSocket, apiToken, name, routes = {}, publicUrl = "", trustedProxies = [], emit = () => {}, onSignIn = () => {}, now = Date.now }) {
  const publicOrigin = publicUrl ? new URL(publicUrl).origin : null;
  const open = new Map(); // session id -> its unfinished responses
  const touched = new Map(); // session id -> when
  let code = null;
  let codeTries = 0;

  // The browser's address. Behind a proxy that is what the proxy says, and
  // only a proxy we were told about (or one on this machine) is believed.
  function ipOf(req) {
    const peer = plainIp(req.socket.remoteAddress);
    if (peer !== "127.0.0.1" && peer !== "::1" && !trustedProxies.includes(peer)) return peer;
    const forwarded = String(req.headers["x-forwarded-for"] || "").split(",").pop();
    return plainIp(forwarded.trim()) || peer;
  }

  function setupCode() {
    if (password.isSet()) return null;
    if (!code) {
      code = newCode();
      codeTries = 0;
      emit({ type: "setup_code", code });
    }
    return code;
  }

  // Another website can't use the cookie of someone who is signed in here,
  // and neither can another program's page on this same machine.
  function fromOurPage(req) {
    if (req.headers["sec-fetch-site"] === "cross-site") return false;
    const origin = req.headers.origin;
    if (!origin || origin === publicOrigin) return true;
    try {
      const { protocol, host } = new URL(origin);
      return /^https?:$/.test(protocol) && host === String(req.headers.host || "").toLowerCase();
    } catch {
      return false;
    }
  }

  function sessionOf(req) {
    const found = sessions.verify(`Bearer ${readCookie(req.headers.cookie, COOKIE)}`);
    if (!found) return null;
    const seen = Date.parse(found.last_seen_at || found.paired_at);
    if (now() - seen > SESSION_DAYS * DAY_MS) {
      endSession(found.id);
      return null;
    }
    if (now() - (touched.get(found.id) ?? 0) > TOUCH_EVERY_MS) {
      touched.set(found.id, now());
      sessions.touch(found.id);
      sessions.setAddress(found.id, ipOf(req), null);
    }
    return found;
  }

  function endSession(id) {
    const removed = sessions.revoke(id);
    touched.delete(id);
    for (const res of open.get(id) ?? []) if (!res.writableEnded) res.destroy(); // its event streams
    open.delete(id);
    return removed;
  }

  const isHttps = (req) => (publicOrigin !== null && publicOrigin.startsWith("https:") && new URL(publicOrigin).host === req.headers.host) || req.headers["x-forwarded-proto"] === "https";

  function cookie(req, value, days = SESSION_DAYS) {
    return `${COOKIE}=${value}; Path=/; HttpOnly; SameSite=Lax; Max-Age=${days * 24 * 3600}${isHttps(req) ? "; Secure" : ""}`;
  }

  function startSession(req, res, body) {
    const label = browserName(req.headers["user-agent"]);
    const { id, secret } = sessions.pair(label);
    const ip = ipOf(req);
    sessions.touch(id);
    sessions.setAddress(id, ip, null);
    touched.set(id, now());
    onSignIn(body);
    emit({ type: "browser_signed_in", browser: label, ip });
    sendJson(res, 200, {}, { "set-cookie": cookie(req, `${id}.${secret}`) });
  }

  async function signIn(req, res) {
    const body = await readJson(req);
    const said = await password.check(body.password, ipOf(req));
    if (said === "ok") return startSession(req, res, body);
    if (said === "unset") throw httpError(409, "This server has no password yet. Reload this page.");
    if (said === "blocked") throw httpError(429, "Too many wrong passwords. Try again in 15 minutes.");
    emit({ type: "wrong_password", ip: ipOf(req) });
    throw httpError(401, "Wrong password.");
  }

  // The first visit chooses the password. The code from the log shows that
  // it is the server's owner who does.
  async function setUp(req, res) {
    const body = await readJson(req);
    const want = setupCode();
    if (!want) throw httpError(409, "This server already has a password. Reload this page.");
    const given = String(body.code || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
    if (!sameText(given, want.replace("-", ""))) {
      if (++codeTries >= MAX_CODE_TRIES) {
        code = null;
        setupCode();
        throw httpError(429, "Too many wrong codes. There is a new one in the server's log.");
      }
      throw httpError(401, "That isn't the code in the server's log.");
    }
    code = null; // two at once: the second finds another code
    try {
      await password.set(body.password);
    } catch (err) {
      code = want;
      throw httpError(400, sentence(err.message));
    }
    emit({ type: "password_set" });
    startSession(req, res, body);
  }

  async function changePassword({ req, session }) {
    const body = await readJson(req);
    const said = await password.check(body.current, ipOf(req));
    if (said === "blocked") throw httpError(429, "Too many wrong passwords. Try again in 15 minutes.");
    if (said !== "ok") throw httpError(403, "The current password is wrong.");
    try {
      await password.set(body.password);
    } catch (err) {
      throw httpError(400, sentence(err.message));
    }
    for (const s of sessions.list()) if (s.id !== session.id) endSession(s.id);
    emit({ type: "password_set" });
    return {};
  }

  const own = {
    "POST /server/password": changePassword,
    "GET /server/browsers": ({ session }) =>
      sessions.list().map((s) => ({ id: s.id, name: s.name, lastSeenAt: Date.parse(s.last_seen_at || s.paired_at), ip: s.last_ip, current: s.id === session.id })),
    "DELETE /server/browsers/*": ({ arg }) => ({ removed: endSession(arg) }),
    "POST /server/signout": ({ req, res, session }) => {
      sendJson(res, 200, {}, { "set-cookie": cookie(req, "", 0) });
      endSession(session.id);
    },
    ...routes,
  };

  function findRoute(method, pathname) {
    const exact = own[`${method} ${pathname}`];
    if (exact) return { run: exact, arg: null };
    const at = pathname.lastIndexOf("/");
    const run = own[`${method} ${pathname.slice(0, at)}/*`];
    try {
      return run ? { run, arg: decodeURIComponent(pathname.slice(at + 1)) } : null;
    } catch {
      return null;
    }
  }

  function proxy(req, res) {
    const headers = buildUpstreamRequest(req.headers, apiToken);
    delete headers.cookie;
    if (req.headers["accept-encoding"]) headers["accept-encoding"] = req.headers["accept-encoding"];
    if (req.headers["content-length"]) headers["content-length"] = req.headers["content-length"];
    else if (req.headers["transfer-encoding"]) headers["transfer-encoding"] = "chunked";
    const up = http.request({ ...connectOpts(apiSocket), method: req.method, path: req.url, headers, agent: false });
    up.on("error", () => {
      if (res.headersSent) res.destroy();
      else sendJson(res, 502, { detail: "Kotoba is starting, or has a problem. Try again in a moment." });
    });
    up.on("response", (answer) => {
      const out = {};
      for (const [k, v] of Object.entries(answer.headers)) if (!HOP_BY_HOP.has(k)) out[k] = v;
      res.writeHead(answer.statusCode, out);
      res.flushHeaders(); // an event stream may say nothing for a while
      pipeline(answer, res, () => {});
    });
    res.on("close", () => up.destroy());
    pipeline(req, up, () => {});
  }

  async function serveFile(req, res, pathname, session) {
    if (req.method !== "GET" && req.method !== "HEAD") throw httpError(405, "Method not allowed.");
    const file = chooseStaticFile(distDir, pathname);
    if (!file) throw httpError(403, "Forbidden.");
    let data = await fs.promises.readFile(file).catch(() => null);
    if (!data) throw httpError(404, "Not found.");
    const isPage = path.basename(file) === "index.html";
    if (isPage) {
      const state = session ? "app" : password.isSet() ? "signin" : "setup";
      if (state === "setup") setupCode();
      const attr = (s) => s.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;");
      const meta = `<meta name="kotoba-server" content="${state}" data-name="${attr(name)}" />`;
      data = Buffer.from(data.toString("utf8").replace("</head>", () => `${meta}</head>`));
    }
    res.writeHead(200, {
      "content-type": contentTypeFor(file),
      "content-length": data.length,
      "cache-control": isPage ? "no-store" : cacheControlFor(file),
      // Being used keeps a browser signed in.
      ...(isPage && session ? { "set-cookie": cookie(req, readCookie(req.headers.cookie, COOKIE)) } : {}),
      ...(isPage ? { "content-security-policy": APP_CSP } : {}),
    });
    res.end(req.method === "HEAD" ? undefined : data);
  }

  async function handle(req, res) {
    res.setHeader("x-content-type-options", "nosniff");
    res.setHeader("x-frame-options", "DENY");
    res.setHeader("referrer-policy", "same-origin");
    const { pathname } = new URL(req.url, "http://kotoba");
    const isApi = pathname === "/api" || pathname.startsWith("/api/");
    const session = sessionOf(req);
    if (!isApi && !pathname.startsWith("/server/")) return serveFile(req, res, pathname, session);

    if (!fromOurPage(req)) throw httpError(403, "This request came from another website.");
    if (`${req.method} ${pathname}` === "POST /server/signin") return signIn(req, res);
    if (`${req.method} ${pathname}` === "POST /server/setup") return setUp(req, res);
    if (!session) throw httpError(401, "Sign in first.");

    let running = open.get(session.id);
    if (!running) open.set(session.id, (running = new Set()));
    running.add(res);
    res.on("close", () => running.delete(res));

    if (isApi) {
      if (isMainOnly(pathname) || /^\/api\/shutdown\/?$/.test(decodeURIComponent(pathname))) throw httpError(403, "Forbidden.");
      return proxy(req, res);
    }
    const route = findRoute(req.method, pathname);
    if (!route) throw httpError(404, "Not found.");
    const answer = await route.run({ req, res, session, arg: route.arg, body: () => readJson(req) });
    if (answer !== undefined && !res.headersSent) sendJson(res, 200, answer);
  }

  const server = http.createServer({ requestTimeout: 0 }, (req, res) => { // big uploads take a while
    res.on("error", () => {});
    handle(req, res).catch((err) => {
      if (res.headersSent || res.destroyed) return res.destroy();
      if (!err.status) emit({ type: "error", code: "web", message: err.message });
      // What is left of a refused upload isn't read, so the connection ends.
      sendJson(res, err.status || 500, { detail: err.status ? err.message : "Something went wrong. The server's log has the details." }, req.complete ? {} : { connection: "close" });
    });
  });
  server.on("connection", (socket) => {
    if (!isPrivate(socket.remoteAddress) && socket.remoteAddress !== "::1") socket.destroy();
  });

  return {
    server,
    setupCode,
    start: ({ port = DEFAULT_WEB_PORT, host = "0.0.0.0" } = {}) =>
      /** @type {Promise<void>} */ (new Promise((resolve, reject) => {
        server.once("error", reject);
        server.listen(port, host, () => {
          server.off("error", reject);
          setupCode();
          resolve();
        });
      })),
    stop() {
      server.close();
      server.closeAllConnections();
    },
  };
}

const sentence = (text) => `${text[0].toUpperCase()}${text.slice(1)}.`;

module.exports = { createWeb, httpError, browserName, DEFAULT_WEB_PORT, COOKIE };
