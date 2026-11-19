// The kotoba://app custom scheme (ADR 0030). No `electron` import, so it
// runs under plain `node --test`; main.js passes `handleRequest` to
// protocol.handle().
//
//   kotoba://app/api/*   -> proxied over the api's unix socket (token added)
//   kotoba://app/<other> -> a static file from the web build, SPA fallback
//                           (dev mode with a Vite server: forwarded to it, so
//                           the page gets hot module reloading)
//
// The renderer never sees the token or the socket, and nothing listens on
// a TCP port.
"use strict";

const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { Readable } = require("node:stream");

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
    const req = httpRequest({ socketPath, method: request.method, path: url.pathname + url.search, headers });
    const fail = (err) => resolve(new Response(`Kotoba api unreachable: ${err.message}`, { status: 502, headers: { "content-type": "text/plain" } }));
    req.on("error", fail);
    req.on("response", (res) => {
      const nullBody = request.method === "HEAD" || [101, 204, 205, 304].includes(res.statusCode);
      if (nullBody) res.resume();
      const response = new Response(nullBody ? null : Readable.toWeb(res), {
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
      if (nullBody) res.resume();
      resolve(
        new Response(nullBody ? null : Readable.toWeb(res), {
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
    headers: { "content-type": contentTypeFor(file), "content-length": String(data.length), "cache-control": cacheControlFor(file) },
  });
}

// protocol.handle("kotoba", (request) => handleRequest(request, opts))
// `devServer` (dev mode only) sends everything but /api/* to Vite instead of
// `distDir`.
async function handleRequest(request, { socketPath, token, distDir, httpRequest, devServer }) {
  let url;
  try {
    url = new URL(request.url);
  } catch {
    return new Response("Bad request", { status: 400 });
  }
  if (url.protocol !== `${SCHEME}:` || url.hostname !== "app") return new Response("Not found", { status: 404 });
  if (url.pathname === "/api" || url.pathname.startsWith("/api/")) {
    return proxyToSocket(request, { socketPath, token, url, httpRequest });
  }
  if (devServer) return proxyToDevServer(request, { devServer, url, httpRequest });
  return serveStatic(request, { distDir, url });
}

// GET `urlPath` over the socket; resolves { status, body } or rejects.
// Used for the startup health poll.
function getOverSocket(socketPath, urlPath, { timeoutMs = 2000, httpRequest = http.request } = {}) {
  return new Promise((resolve, reject) => {
    const req = httpRequest({ socketPath, method: "GET", path: urlPath, headers: { host: UPSTREAM_HOST }, timeout: timeoutMs }, (res) => {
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

module.exports = { SCHEME, APP_ORIGIN, UPSTREAM_HOST, buildUpstreamRequest, responseHeadersToForward, chooseStaticFile, contentTypeFor, proxyToDevServer, handleRequest, getOverSocket };
