// The kotoba://app custom scheme (ADR 0030). No `electron` import, so it
// runs under plain `node --test`; main.js passes `handleRequest` to
// protocol.handle().
//
//   kotoba://app/api/*   -> proxied over the api's unix socket (token added)
//   kotoba://app/<other> -> a static file from the web build, SPA fallback
//                           (dev mode with a Vite server: forwarded to it, so
//                           the page gets hot module reloading)
//
// The renderer never sees the token or the socket. `socketPath` here is an
// endpoint (src/endpoint.js): the unix socket path on Linux, so nothing
// listens on a TCP port; a token-guarded loopback port on Windows (ADR 0037).
"use strict";

const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { Readable } = require("node:stream");

const { connectOpts } = require("./endpoint");

const SCHEME = "kotoba";
const APP_ORIGIN = "kotoba://app";
// What the Python guards (apps/api/app/security.py) are told to accept
// via KOTOBA_ALLOWED_HOSTS / ENGINE_ALLOWED_HOSTS.
const UPSTREAM_HOST = "kotoba";

// Request headers never forwarded: the proxy sets its own Host/auth, the
// Origin/Sec-Fetch-* family would trip the cross-site guard (the api sees a
// local caller, not a web page), hop-by-hop headers belong to one hop, and
// accept-encoding is forced to identity (a unix socket has no bandwidth to
// save, and the Response we build must not carry a content-encoding).
const DROP_REQUEST = new Set(["host", "origin", "referer", "authorization", "connection", "keep-alive", "te", "trailer", "transfer-encoding", "upgrade", "proxy-authorization", "accept-encoding", "content-length"]);

function buildUpstreamRequest(headers, token) {
  const out = {};
  const entries = typeof headers.entries === "function" ? [...headers.entries()] : Object.entries(headers);
  for (const [k, v] of entries) {
    const key = k.toLowerCase();
    if (DROP_REQUEST.has(key) || key.startsWith("sec-fetch-") || key.startsWith("sec-ch-")) continue;
    out[key] = v;
  }
  out.host = UPSTREAM_HOST;
  out["accept-encoding"] = "identity";
  if (token) out.authorization = `Bearer ${token}`;
  return out;
}

const FORWARD_RESPONSE = new Set(["content-type", "content-length", "content-range", "accept-ranges", "cache-control", "content-disposition", "etag", "last-modified"]);

function responseHeadersToForward(upstream) {
  const out = [];
  for (const [k, v] of Object.entries(upstream)) {
    if (FORWARD_RESPONSE.has(k.toLowerCase()) && v !== undefined) out.push([k.toLowerCase(), Array.isArray(v) ? v.join(", ") : String(v)]);
  }
  return out;
}

const CONTENT_TYPES = {
  ".html": "text/html; charset=utf-8",
  ".js": "text/javascript; charset=utf-8",
  ".mjs": "text/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".map": "application/json; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".jpg": "image/jpeg",
  ".jpeg": "image/jpeg",
  ".gif": "image/gif",
  ".webp": "image/webp",
  ".ico": "image/x-icon",
  ".woff": "font/woff",
  ".woff2": "font/woff2",
  ".ttf": "font/ttf",
  ".txt": "text/plain; charset=utf-8",
  ".wasm": "application/wasm",
  // The bundled voice samples (apps/web/public/voice-samples, Opus in Ogg).
  ".opus": "audio/ogg",
};

function contentTypeFor(file) {
  return CONTENT_TYPES[path.extname(file).toLowerCase()] || "application/octet-stream";
}

// Absolute path of the file to serve for `urlPath` (a URL pathname), or
// null if the path escapes `distDir`. A path that isn't a file (a client
// route, a missing asset) falls back to index.html, like the api did.
function chooseStaticFile(distDir, urlPath, isFile = (f) => fs.statSync(f, { throwIfNoEntry: false })?.isFile() === true) {
  let decoded;
  try {
    decoded = decodeURIComponent(urlPath);
  } catch {
    return null;
  }
  if (decoded.includes("\0")) return null;
  const root = path.resolve(distDir);
  const candidate = path.resolve(root, "." + path.posix.sep + decoded);
  const rel = path.relative(root, candidate);
  if (rel.startsWith("..") || path.isAbsolute(rel)) return null;
  if (rel !== "" && isFile(candidate)) return candidate;
  return path.join(root, "index.html");
}

function cacheControlFor(file) {
  // index.html names the content-hashed bundles; it must always revalidate.
  return path.basename(file) === "index.html" ? "no-cache" : "public, max-age=3600";
}

// Streams `request` (a web Request) to the unix socket and resolves to a
// web Response whose body is the upstream stream (SSE and Range work
// because nothing is buffered). Request bodies stream too (1 GiB uploads).
function proxyToSocket(request, { socketPath, token, url, httpRequest = http.request }) {
  return new Promise((resolve) => {
    const headers = buildUpstreamRequest(request.headers, token);
    const hasBody = request.body && request.method !== "GET" && request.method !== "HEAD";
    if (hasBody) headers["transfer-encoding"] = "chunked";
    const req = httpRequest({ ...connectOpts(socketPath), method: request.method, path: url.pathname + url.search, headers });
    let responded = false;
    const fail = (err) => resolve(new Response(`Kotoba api unreachable: ${err.message}`, { status: 502, headers: { "content-type": "text/plain" } }));
    req.on("error", fail);
    // The upstream socket closed before any response (api worker restarted):
    // without this the promise could stay pending and the renderer's fetch
    // would hang forever. (A no-op after a response: resolve is idempotent.)
    req.on("close", () => {
      if (!responded) fail(new Error("connection closed before a response"));
    });
    req.on("response", (res) => {
      responded = true;
      const nullBody = request.method === "HEAD" || [101, 204, 205, 304].includes(res.statusCode);
      // A reset while it is drained must not become an unhandled "aborted"
      // error in the main process (#206); with a body, Readable.toWeb
      // below listens for errors.
      if (nullBody) res.on("error", () => {}).resume();
      else {
        // Mid-body drop: make sure the web stream errors instead of stalling.
        const abortBody = () => {
          if (!res.destroyed) res.destroy(new Error("upstream connection aborted"));
        };
        res.on("aborted", abortBody);
        res.on("close", () => {
          if (!res.complete) abortBody();
        });
      }
      const response = new Response(nullBody ? null : /** @type {any} */ (Readable.toWeb(res)), {
        status: res.statusCode,
        statusText: res.statusMessage,
        headers: responseHeadersToForward(res.headers),
      });
      resolve(response);
    });
    // Page closed the SSE stream / cancelled the download / navigated away.
    if (request.signal) {
      const abort = () => req.destroy();
      if (request.signal.aborted) abort();
      else request.signal.addEventListener("abort", abort, { once: true });
    }
    if (hasBody) {
      const body = Readable.fromWeb(request.body);
      body.on("error", (err) => req.destroy(err));
      body.pipe(req);
    } else {
      req.end();
    }
  });
}

// Forwards a non-api request to the Vite dev server (`devServer` is its
// origin, e.g. http://127.0.0.1:5173) and streams the answer back, so module
// requests and HMR-updated files come straight from Vite. Not used by
// release builds.
function proxyToDevServer(request, { devServer, url, httpRequest = http.request }) {
  return new Promise((resolve) => {
    const target = new URL(devServer);
    const headers = {};
    const entries = typeof request.headers.entries === "function" ? [...request.headers.entries()] : Object.entries(request.headers);
    for (const [k, v] of entries) {
      const key = k.toLowerCase();
      if (DROP_REQUEST.has(key) || key.startsWith("sec-fetch-") || key.startsWith("sec-ch-")) continue;
      headers[key] = v;
    }
    headers.host = target.host;
    headers["accept-encoding"] = "identity";
    const req = httpRequest({ hostname: target.hostname, port: target.port, method: request.method, path: url.pathname + url.search, headers });
    const fail = (err) => resolve(new Response(`Vite dev server unreachable: ${err.message}`, { status: 502, headers: { "content-type": "text/plain" } }));
    req.on("error", fail);
    req.on("response", (res) => {
      const nullBody = request.method === "HEAD" || [101, 204, 205, 304].includes(res.statusCode);
      if (nullBody) res.on("error", () => {}).resume(); // (#206, as above)
      resolve(
        new Response(nullBody ? null : /** @type {any} */ (Readable.toWeb(res)), {
          status: res.statusCode,
          statusText: res.statusMessage,
          headers: responseHeadersToForward(res.headers),
        }),
      );
    });
    if (request.signal) {
      const abort = () => req.destroy();
      if (request.signal.aborted) abort();
      else request.signal.addEventListener("abort", abort, { once: true });
    }
    req.end();
  });
}

// Content-Security-Policy for the app's HTML (index.html). Defense in depth:
// the page renders untrusted book text, and although React escapes it and
// nothing renders raw HTML, a script that ever got in could use the whole
// api through this scheme. Only the app's own origin may supply scripts,
// styles and data; audio and images may also be in-memory blob:/data:
// URLs (MediaSource playback, the pairing QR). React's `style={...}` sets
// CSSOM properties, which style-src doesn't restrict. Not sent in dev mode
// (Vite's HMR client needs inline scripts and its websocket).
const APP_CSP = [
  "default-src 'self'",
  "script-src 'self'",
  "style-src 'self'",
  "img-src 'self' blob: data:",
  "media-src 'self' blob: data:",
  "font-src 'self' data:",
  "connect-src 'self'",
  "worker-src 'self' blob:",
  "object-src 'none'",
  "base-uri 'none'",
  "form-action 'none'",
  "frame-ancestors 'none'",
].join("; ");

async function serveStatic(request, { distDir, url }) {
  if (request.method !== "GET" && request.method !== "HEAD") {
    return new Response("Method not allowed", { status: 405, headers: { allow: "GET, HEAD" } });
  }
  const file = chooseStaticFile(distDir, url.pathname);
  if (!file) return new Response("Forbidden", { status: 403 });
  let data;
  try {
    data = await fs.promises.readFile(file);
  } catch {
    return new Response("Not found", { status: 404 });
  }
  return new Response(request.method === "HEAD" ? null : data, {
    status: 200,
    headers: {
      "content-type": contentTypeFor(file),
      "content-length": String(data.length),
      "cache-control": cacheControlFor(file),
      ...(path.extname(file).toLowerCase() === ".html" ? { "content-security-policy": APP_CSP } : {}),
    },
  });
}

// ---- cover cache ------------------------------------------------------
// Responses served through a custom scheme aren't in Chromium's HTTP cache,
// so versioned covers (`/api/docs/<id>/cover?v=<n>`, immutable by
// construction) are cached here: on disk as `<id>-<v>.<ext>` plus a small
// in-memory LRU of buffers.
const COVER_RE = /^\/api\/docs\/([A-Za-z0-9_-]+)\/cover$/;
const COVER_EXT = { "image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif" };
const COVER_TYPES = { png: "image/png", jpg: "image/jpeg", webp: "image/webp", gif: "image/gif" };
const COVER_MAX_BYTES = 5 * 1024 * 1024;
const COVER_MEM_BYTES = 32 * 1024 * 1024;
const COVER_CACHE_CONTROL = "public, max-age=31536000, immutable";

function createCoverCache({ dir, fsImpl = fs, memBytes = COVER_MEM_BYTES, maxBytes = COVER_MAX_BYTES }) {
  const mem = new Map(); // key -> { data, type }; insertion order = LRU order
  let memUsed = 0;
  const remember = (key, entry) => {
    if (mem.has(key)) memUsed -= mem.get(key).data.length;
    mem.delete(key);
    mem.set(key, entry);
    memUsed += entry.data.length;
    while (memUsed > memBytes && mem.size > 1) {
      const [oldest, e] = mem.entries().next().value;
      mem.delete(oldest);
      memUsed -= e.data.length;
    }
  };
  return {
    async get(id, v) {
      const key = `${id}-${v}`;
      const hit = mem.get(key);
      if (hit) {
        remember(key, hit);
        return hit;
      }
      for (const ext of Object.keys(COVER_TYPES)) {
        try {
          const data = await fsImpl.promises.readFile(path.join(dir, `${key}.${ext}`));
          const entry = { data, type: COVER_TYPES[ext] };
          remember(key, entry);
          return entry;
        } catch {
          /* try the next extension */
        }
      }
      return null;
    },
    async put(id, v, type, data) {
      const ext = COVER_EXT[type];
      if (!ext || data.length > maxBytes) return;
      const key = `${id}-${v}`;
      try {
        await fsImpl.promises.mkdir(dir, { recursive: true });
        const final = path.join(dir, `${key}.${ext}`);
        const tmp = `${final}.${process.pid}.${Date.now()}.tmp`;
        await fsImpl.promises.writeFile(tmp, data);
        await fsImpl.promises.rename(tmp, final);
        // Prune this doc's other versions.
        const prefix = `${id}-`;
        for (const name of await fsImpl.promises.readdir(dir)) {
          if (name.startsWith(prefix) && /^\d+\.(png|jpg|webp|gif)$/.test(name.slice(prefix.length)) && name !== path.basename(final)) {
            await fsImpl.promises.rm(path.join(dir, name), { force: true });
            mem.delete(name.replace(/\.[a-z]+$/, ""));
          }
        }
        remember(key, { data, type: COVER_TYPES[ext] });
      } catch {
        /* a cache write failure must never break serving */
      }
    },
  };
}

async function serveCover(request, ctx, cache, id, v) {
  const headers = (type, len) => ({ "content-type": type, "content-length": String(len), "cache-control": COVER_CACHE_CONTROL });
  const hit = await cache.get(id, v);
  if (hit) return new Response(hit.data, { status: 200, headers: headers(hit.type, hit.data.length) });
  await ctx.apiReady;
  const res = await proxyToSocket(request, ctx);
  if (res.status !== 200) return res;
  const data = Buffer.from(await res.arrayBuffer());
  const rawType = res.headers.get("content-type") || "";
  await cache.put(id, v, rawType.split(";")[0].trim().toLowerCase(), data);
  return new Response(data, { status: 200, headers: headers(rawType, data.length) });
}

// Routes that take a file path. Only the main process calls them, with a path
// from a native dialog (src/backup.js): a script that got into the page must
// not be able to write to or read from a path of its choosing.
// Nor say that a download is done (src/latersetup.js).
const MAIN_ONLY = /^\/api\/(backup\/(create|inspect|restore)|setup)(\/|$)/;

function isMainOnly(pathname) {
  try {
    return MAIN_ONLY.test(decodeURIComponent(pathname));
  } catch {
    return true; // the api would decode it some other way
  }
}

// protocol.handle("kotoba", (request) => handleRequest(request, opts))
// `devServer` (dev mode only) sends everything but /api/* to Vite instead of
// `distDir`.
// `apiReady`: resolves once the api answers; what needs it waits until then.
async function handleRequest(request, { socketPath, token, distDir, httpRequest, devServer, coverCache, apiReady }) {
  let url;
  try {
    url = new URL(request.url);
  } catch {
    return new Response("Bad request", { status: 400 });
  }
  if (url.protocol !== `${SCHEME}:` || url.hostname !== "app") return new Response("Not found", { status: 404 });
  // Windows, while it installs (main.js openAppForSetup): the page is served
  // from disk before there is an address for the api.
  if (!socketPath && (url.pathname === "/api" || url.pathname.startsWith("/api/"))) {
    return new Response("Kotoba is still setting up", { status: 503, headers: { "retry-after": "5" } });
  }
  if (coverCache && request.method === "GET") {
    const m = COVER_RE.exec(url.pathname);
    const v = url.searchParams.get("v");
    if (m && v !== null && /^\d+$/.test(v)) return serveCover(request, { socketPath, token, url, httpRequest, apiReady }, coverCache, m[1], v);
  }
  if (url.pathname === "/api" || url.pathname.startsWith("/api/")) {
    if (isMainOnly(url.pathname)) return new Response("Forbidden", { status: 403 });
    await apiReady;
    return proxyToSocket(request, { socketPath, token, url, httpRequest });
  }
  if (devServer) return proxyToDevServer(request, { devServer, url, httpRequest });
  return serveStatic(request, { distDir, url });
}

// GET `urlPath` over the socket; resolves { status, body } or rejects.
// Used for the startup health poll.
function getOverSocket(socketPath, urlPath, { timeoutMs = 2000, httpRequest = http.request } = {}) {
  return new Promise((resolve, reject) => {
    const req = httpRequest({ ...connectOpts(socketPath), method: "GET", path: urlPath, headers: { host: UPSTREAM_HOST }, timeout: timeoutMs }, (res) => {
      let body = "";
      res.setEncoding("utf8");
      res.on("data", (c) => (body += c));
      res.on("end", () => resolve({ status: res.statusCode, body }));
      res.on("error", reject);
    });
    req.on("timeout", () => req.destroy(new Error("timeout")));
    req.on("error", reject);
    req.end();
  });
}

// Any request over the api's socket with the launch token; resolves
// { status, body } (body parsed as JSON when it is JSON) or rejects. Used by
// the engine launcher (src/engines.js), which talks to the api from the main
// process, not through the window.
/**
 * @param {any} socketPath
 * @param {{ method?: string, path: string, token?: string, json?: any, timeoutMs?: number, headers?: Record<string, string>, httpRequest?: typeof http.request }} options
 * @returns {Promise<{ status: number, body: any }>}
 */
function requestOverSocket(socketPath, { method = "GET", path: urlPath, token, json, timeoutMs = 5000, headers: extra = {}, httpRequest = http.request }) {
  return new Promise((resolve, reject) => {
    const payload = json === undefined ? null : JSON.stringify(json);
    /** @type {Record<string, any>} */
    const headers = { ...extra, host: UPSTREAM_HOST };
    if (token) headers.authorization = `Bearer ${token}`;
    if (payload !== null) {
      headers["content-type"] = "application/json";
      headers["content-length"] = Buffer.byteLength(payload);
    }
    const req = httpRequest({ ...connectOpts(socketPath), method, path: urlPath, headers, timeout: timeoutMs }, (res) => {
      let body = "";
      res.setEncoding("utf8");
      res.on("data", (c) => (body += c));
      res.on("end", () => {
        let parsed = body;
        try {
          parsed = JSON.parse(body);
        } catch {
          // not JSON: hand back the text
        }
        resolve({ status: res.statusCode, body: parsed });
      });
      res.on("error", reject);
    });
    req.on("timeout", () => req.destroy(new Error("timeout")));
    req.on("error", reject);
    if (payload !== null) req.write(payload);
    req.end();
  });
}

module.exports = { requestOverSocket, createCoverCache, SCHEME, APP_ORIGIN, UPSTREAM_HOST, buildUpstreamRequest, responseHeadersToForward, chooseStaticFile, contentTypeFor, proxyToDevServer, handleRequest, getOverSocket };
