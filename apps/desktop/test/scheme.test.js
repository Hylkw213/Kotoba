"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const scheme = require("../src/scheme");

test("buildUpstreamRequest: sets Host and token, drops Origin/Sec-Fetch-*, keeps Range", () => {
  const out = scheme.buildUpstreamRequest(
    new Headers({
      Origin: "kotoba://app",
      "Sec-Fetch-Site": "same-origin",
      "Sec-Fetch-Mode": "cors",
      "sec-ch-ua": "x",
      Referer: "kotoba://app/",
      Authorization: "Bearer forged",
      Host: "evil",
      Range: "bytes=10-",
      "Content-Type": "application/json",
      "Accept-Encoding": "gzip, br",
      "Content-Length": "5",
    }),
    "tok",
  );
  assert.deepEqual(out, { range: "bytes=10-", "content-type": "application/json", host: "kotoba", "accept-encoding": "identity", authorization: "Bearer tok" });
});

test("buildUpstreamRequest: accepts a plain object and omits auth without a token", () => {
  const out = scheme.buildUpstreamRequest({ Accept: "text/event-stream" }, null);
  assert.deepEqual(out, { accept: "text/event-stream", host: "kotoba", "accept-encoding": "identity" });
});

test("responseHeadersToForward: allowlist only", () => {
  const out = scheme.responseHeadersToForward({
    "content-type": "audio/ogg",
    "content-length": "10",
    "content-range": "bytes 0-9/100",
    "accept-ranges": "bytes",
    "cache-control": "no-cache",
    "content-disposition": 'attachment; filename="a.m4b"',
    etag: '"x"',
    "set-cookie": "a=b",
    "content-encoding": "gzip",
    "transfer-encoding": "chunked",
    server: "uvicorn",
  });
  assert.deepEqual(Object.fromEntries(out), {
    "content-type": "audio/ogg",
    "content-length": "10",
    "content-range": "bytes 0-9/100",
    "accept-ranges": "bytes",
    "cache-control": "no-cache",
    "content-disposition": 'attachment; filename="a.m4b"',
    etag: '"x"',
  });
});

function makeDist() {
  const dist = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-dist-"));
  fs.mkdirSync(path.join(dist, "assets"));
  fs.writeFileSync(path.join(dist, "index.html"), "<html>app</html>");
  fs.writeFileSync(path.join(dist, "assets", "app-abc.js"), "console.log(1)");
  fs.writeFileSync(path.join(dist, "assets", "my file.css"), "a{}");
  fs.writeFileSync(path.join(dist, "secret.txt"), "no");
  return dist;
}

test("chooseStaticFile: files, SPA fallback, traversal", () => {
  const dist = makeDist();
  const root = path.resolve(dist);
  assert.equal(scheme.chooseStaticFile(dist, "/"), path.join(root, "index.html"));
  assert.equal(scheme.chooseStaticFile(dist, "/assets/app-abc.js"), path.join(root, "assets", "app-abc.js"));
  assert.equal(scheme.chooseStaticFile(dist, "/assets/my%20file.css"), path.join(root, "assets", "my file.css"));
  assert.equal(scheme.chooseStaticFile(dist, "/some/client/route"), path.join(root, "index.html"));
  assert.equal(scheme.chooseStaticFile(dist, "/assets"), path.join(root, "index.html"), "a directory is not a file");
});

test("chooseStaticFile: escapes are refused (null) or contained", () => {
  const dist = makeDist();
  const root = path.resolve(dist);
  for (const p of ["/..%2f..%2fetc/passwd", "/%2e%2e/%2e%2e/etc/passwd", "/assets/../../x", "/%00", "/%zz"]) {
    const r = scheme.chooseStaticFile(dist, p);
    assert.ok(r === null || r.startsWith(root + path.sep), `${p} -> ${r}`);
    assert.ok(r === null || r === path.join(root, "index.html") || fs.statSync(r).isFile(), p);
  }
  assert.equal(scheme.chooseStaticFile(dist, "/%00"), null);
  assert.equal(scheme.chooseStaticFile(dist, "/%zz"), null);
  assert.equal(scheme.chooseStaticFile(dist, "/../secret.txt"), null);
});

test("contentTypeFor", () => {
  assert.match(scheme.contentTypeFor("a.js"), /^text\/javascript/);
  assert.match(scheme.contentTypeFor("a.css"), /^text\/css/);
  assert.equal(scheme.contentTypeFor("voice-samples/kitten-nl.opus"), "audio/ogg");
  assert.match(scheme.contentTypeFor("a.html"), /^text\/html/);
  assert.equal(scheme.contentTypeFor("a.svg"), "image/svg+xml");
  assert.equal(scheme.contentTypeFor("a.woff2"), "font/woff2");
  assert.equal(scheme.contentTypeFor("a.png"), "image/png");
  assert.equal(scheme.contentTypeFor("a.bin"), "application/octet-stream");
});

// --- end to end over a real unix socket -------------------------------

async function withServer(handler, fn) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kt-sock-"));
  const socketPath = path.join(dir, "api.sock");
  const server = http.createServer(handler);
  await new Promise((r) => server.listen(socketPath, r));
  try {
    await fn(socketPath, server);
  } finally {
    server.closeAllConnections();
    await new Promise((r) => server.close(r));
  }
}

const BODY = Buffer.from("0123456789".repeat(10));

function fakeApi(req, res) {
  const url = new URL(req.url, "http://x");
  if (url.pathname === "/api/echo") {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () =>
      res.writeHead(200, { "content-type": "application/json" }).end(JSON.stringify({ method: req.method, url: req.url, headers: req.headers, body: Buffer.concat(chunks).toString() })),
    );
  } else if (url.pathname === "/api/audio") {
    const m = /bytes=(\d+)-(\d*)/.exec(req.headers.range || "");
    if (!m) return res.writeHead(200, { "content-type": "audio/ogg", "content-length": BODY.length, "accept-ranges": "bytes" }).end(BODY);
    const start = +m[1];
    const end = m[2] ? +m[2] : BODY.length - 1;
    res.writeHead(206, { "content-type": "audio/ogg", "content-range": `bytes ${start}-${end}/${BODY.length}`, "content-length": end - start + 1, "accept-ranges": "bytes" });
    res.end(BODY.subarray(start, end + 1));
  } else if (url.pathname === "/api/events") {
    res.writeHead(200, { "content-type": "text/event-stream", "cache-control": "no-cache" });
    res.write("event: one\ndata: 1\n\n");
    setTimeout(() => res.write("event: two\ndata: 2\n\n"), 150);
    req.on("close", () => fakeApi.closed.push("events"));
  } else if (url.pathname === "/api/gone") {
    res.writeHead(204).end();
  } else {
    res.writeHead(404, { "content-type": "application/json" }).end('{"detail":"nope"}');
  }
}
fakeApi.closed = [];

test("handleRequest e2e: JSON request gets Host/token, no Origin; Range gets 206", async () => {
  await withServer(fakeApi, async (socketPath) => {
    const distDir = makeDist();
    const opts = { socketPath, token: "tok", distDir };
    const res = await scheme.handleRequest(new Request("kotoba://app/api/echo?x=1", { method: "POST", headers: { origin: "kotoba://app", "content-type": "text/plain" }, body: "hello", duplex: "half" }), opts);
    assert.equal(res.status, 200);
    const j = await res.json();
    assert.equal(j.method, "POST");
    assert.equal(j.url, "/api/echo?x=1");
    assert.equal(j.body, "hello");
    assert.equal(j.headers.host, "kotoba");
    assert.equal(j.headers.authorization, "Bearer tok");
    assert.equal(j.headers.origin, undefined);

    const part = await scheme.handleRequest(new Request("kotoba://app/api/audio", { headers: { range: "bytes=20-29" } }), opts);
    assert.equal(part.status, 206);
    assert.equal(part.headers.get("content-range"), "bytes 20-29/100");
    assert.equal(part.headers.get("accept-ranges"), "bytes");
    assert.equal(Buffer.from(await part.arrayBuffer()).toString(), "0123456789");

    const none = await scheme.handleRequest(new Request("kotoba://app/api/gone"), opts);
    assert.equal(none.status, 204);
    const nf = await scheme.handleRequest(new Request("kotoba://app/api/other"), opts);
    assert.equal(nf.status, 404);
  });
});

test("handleRequest while the api starts: what needs it waits, the page doesn't", async () => {
  const asked = [];
  const httpRequest = (o) => {
    asked.push(o.path);
    const req = /** @type {any} */ (new (require("node:events").EventEmitter)());
    req.destroy = () => {};
    req.end = () => setImmediate(() => req.emit("error", new Error("reached")));
    return req;
  };
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-start-"));
  fs.writeFileSync(path.join(dir, "index.html"), "<html></html>");
  let ready = /** @type {(v?: unknown) => void} */ (() => {});
  const opts = { socketPath: "/s", token: "t", distDir: dir, httpRequest, apiReady: new Promise((r) => (ready = r)) };
  const books = scheme.handleRequest(new Request("kotoba://app/api/docs"), opts);
  assert.equal((await scheme.handleRequest(new Request("kotoba://app/"), opts)).status, 200);
  assert.deepEqual(asked, []);
  ready();
  assert.equal((await books).status, 502);
  assert.deepEqual(asked, ["/api/docs"]);
});

test("handleRequest during first-run setup (no socket yet): /api answers 503, the page still loads", async () => {
  const distDir = makeDist();
  const opts = { socketPath: null, token: "t", distDir, coverCache: null };
  const api = await scheme.handleRequest(new Request("kotoba://app/api/docs"), opts);
  assert.equal(api.status, 503);
  assert.equal(api.headers.get("retry-after"), "5");
  const cover = await scheme.handleRequest(new Request("kotoba://app/api/docs/abc/cover?v=1"), opts);
  assert.equal(cover.status, 503);
  const page = await scheme.handleRequest(new Request("kotoba://app/"), opts);
  assert.equal(page.status, 200);
});

test("handleRequest e2e: large streamed upload arrives intact", async () => {
  await withServer(fakeApi, async (socketPath) => {
    const big = Buffer.alloc(5 * 1024 * 1024, 7);
    const stream = new ReadableStream({
      start(c) {
        for (let i = 0; i < big.length; i += 65536) c.enqueue(big.subarray(i, i + 65536));
        c.close();
      },
    });
    const res = await scheme.handleRequest(new Request("kotoba://app/api/echo", { method: "PUT", body: stream, duplex: "half" }), { socketPath, token: "t", distDir: makeDist() });
    const j = await res.json();
    assert.equal(j.body.length, big.length);
  });
});

test("handleRequest e2e: SSE chunks arrive as they are written, abort closes upstream", async () => {
  await withServer(fakeApi, async (socketPath) => {
    fakeApi.closed.length = 0;
    const ac = new AbortController();
    const t0 = Date.now();
    const res = await scheme.handleRequest(new Request("kotoba://app/api/events", { signal: ac.signal }), { socketPath, token: "t", distDir: makeDist() });
    assert.equal(res.headers.get("content-type"), "text/event-stream");
    const reader = res.body.getReader();
    const first = await reader.read();
    assert.match(Buffer.from(first.value).toString(), /event: one/);
    assert.ok(Date.now() - t0 < 140, "first event is not held back until the stream ends");
    const second = await reader.read();
    assert.match(Buffer.from(second.value).toString(), /event: two/);
    ac.abort();
    await new Promise((r) => setTimeout(r, 100));
    assert.deepEqual(fakeApi.closed, ["events"]);
  });
});

test("handleRequest: cancelling the response body closes upstream", async () => {
  await withServer(fakeApi, async (socketPath) => {
    fakeApi.closed.length = 0;
    const res = await scheme.handleRequest(new Request("kotoba://app/api/events"), { socketPath, token: "t", distDir: makeDist() });
    const reader = res.body.getReader();
    await reader.read();
    await reader.cancel();
    await new Promise((r) => setTimeout(r, 100));
    assert.deepEqual(fakeApi.closed, ["events"]);
  });
});

test("handleRequest: unreachable socket -> 502", async () => {
  const res = await scheme.handleRequest(new Request("kotoba://app/api/health"), { socketPath: "/nonexistent/api.sock", token: "t", distDir: makeDist() });
  assert.equal(res.status, 502);
});

test("handleRequest: static files, SPA fallback, wrong host, method", async () => {
  const distDir = makeDist();
  const opts = { socketPath: "/nonexistent", token: "t", distDir };
  const js = await scheme.handleRequest(new Request("kotoba://app/assets/app-abc.js"), opts);
  assert.equal(js.status, 200);
  assert.match(js.headers.get("content-type"), /javascript/);
  assert.equal(await js.text(), "console.log(1)");
  const idx = await scheme.handleRequest(new Request("kotoba://app/"), opts);
  assert.equal(await idx.text(), "<html>app</html>");
  assert.equal(idx.headers.get("cache-control"), "no-cache");
  // The page gets a strict CSP: own-origin scripts only, no plugins, no framing.
  const csp = idx.headers.get("content-security-policy");
  assert.match(csp, /script-src 'self'(;|$)/);
  assert.match(csp, /object-src 'none'/);
  assert.match(csp, /frame-ancestors 'none'/);
  assert.doesNotMatch(csp, /unsafe-(inline|eval)/);
  assert.equal(js.headers.get("content-security-policy"), null, "only HTML carries the policy");
  const spa = await scheme.handleRequest(new Request("kotoba://app/doc/123"), opts);
  assert.equal(await spa.text(), "<html>app</html>");
  assert.ok(spa.headers.get("content-security-policy"));
  const other = await scheme.handleRequest(new Request("kotoba://evil/x"), opts);
  assert.equal(other.status, 404);
  const post = await scheme.handleRequest(new Request("kotoba://app/x", { method: "POST", body: "a" }), opts);
  assert.equal(post.status, 405);
});

test("getOverSocket", async () => {
  await withServer((req, res) => res.writeHead(200).end(req.headers.host), async (socketPath) => {
    const r = await scheme.getOverSocket(socketPath, "/api/health");
    assert.deepEqual(r, { status: 200, body: "kotoba" });
  });
  await assert.rejects(scheme.getOverSocket("/nonexistent/x.sock", "/"));
});

// A fake http.request that records its options and answers like Vite.
function fakeDevRequest(calls, { status = 200, headers = { "content-type": "text/javascript" }, body = "export {}" } = {}) {
  return (opts) => {
    calls.push(opts);
    const req = new (require("node:events").EventEmitter)();
    req.end = () => {
      const { Readable } = require("node:stream");
      const res = Readable.from([Buffer.from(body)]);
      res.statusCode = status;
      res.statusMessage = "";
      res.headers = headers;
      setImmediate(() => req.emit("response", res));
    };
    req.destroy = () => {};
    return req;
  };
}

test("handleRequest: with a devServer, non-api requests are forwarded to it, not served from distDir", async () => {
  const calls = [];
  const res = await scheme.handleRequest(
    new Request("kotoba://app/src/main.tsx?t=1", { headers: { origin: "kotoba://app", "sec-fetch-site": "same-origin", accept: "*/*" } }),
    { socketPath: "/nope", token: "t", distDir: "/does/not/exist", devServer: "http://127.0.0.1:5173", httpRequest: fakeDevRequest(calls) },
  );
  assert.equal(res.status, 200);
  assert.equal(res.headers.get("content-type"), "text/javascript");
  assert.equal(await res.text(), "export {}");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].hostname, "127.0.0.1");
  assert.equal(calls[0].port, "5173");
  assert.equal(calls[0].method, "GET");
  assert.equal(calls[0].path, "/src/main.tsx?t=1");
  assert.equal(calls[0].socketPath, undefined);
  assert.equal(calls[0].headers.host, "127.0.0.1:5173");
  assert.equal(calls[0].headers.accept, "*/*");
  assert.equal(calls[0].headers.origin, undefined);
  assert.equal(calls[0].headers["sec-fetch-site"], undefined);
  assert.equal(calls[0].headers.authorization, undefined);
});

test("handleRequest: with a devServer, /api/* still goes to the socket with the token", async () => {
  const calls = [];
  await scheme.handleRequest(new Request("kotoba://app/api/health"), { socketPath: "/run/api.sock", token: "tok", distDir: "/d", devServer: "http://127.0.0.1:5173", httpRequest: fakeDevRequest(calls) });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].socketPath, "/run/api.sock");
  assert.equal(calls[0].headers.authorization, "Bearer tok");
  assert.equal(calls[0].hostname, undefined);
});

test("handleRequest: devServer unreachable gives a 502", async () => {
  const httpRequest = () => {
    const req = new (require("node:events").EventEmitter)();
    req.end = () => setImmediate(() => req.emit("error", new Error("ECONNREFUSED")));
    return req;
  };
  const res = await scheme.handleRequest(new Request("kotoba://app/"), { socketPath: "/s", token: "t", distDir: "/d", devServer: "http://127.0.0.1:5173", httpRequest });
  assert.equal(res.status, 502);
});

// --- cover cache -------------------------------------------------------

const PNG = Buffer.from("89504e470d0a1a0a0000", "hex");

function coverApi(hits, { type = "image/png", status = 200, body = PNG } = {}) {
  return (req, res) => {
    hits.push(req.url);
    res.writeHead(status, { "content-type": type, "cache-control": "public, max-age=3600" }).end(body);
  };
}

test("cover cache: versioned miss proxies and caches, hit is served without the api", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kt-cov-"));
  const hits = [];
  const cache = scheme.createCoverCache({ dir });
  await withServer(coverApi(hits), async (socketPath) => {
    const opts = { socketPath, token: "t", distDir: makeDist(), coverCache: cache };
    const a = await scheme.handleRequest(new Request("kotoba://app/api/docs/d1/cover?v=5"), opts);
    assert.equal(a.status, 200);
    assert.equal(a.headers.get("cache-control"), "public, max-age=31536000, immutable");
    assert.deepEqual(Buffer.from(await a.arrayBuffer()), PNG);
    assert.deepEqual(fs.readdirSync(dir), ["d1-5.png"]);
    const b = await scheme.handleRequest(new Request("kotoba://app/api/docs/d1/cover?v=5"), opts);
    assert.equal(b.headers.get("content-type"), "image/png");
    assert.deepEqual(Buffer.from(await b.arrayBuffer()), PNG);
    assert.equal(hits.length, 1);
    // A fresh cache object (new launch) still hits the disk file.
    const c = await scheme.handleRequest(new Request("kotoba://app/api/docs/d1/cover?v=5"), { ...opts, coverCache: scheme.createCoverCache({ dir }) });
    assert.equal(c.status, 200);
    assert.equal(hits.length, 1);
  });
});

test("cover cache: new version prunes the old file; unversioned and non-200 are not cached", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kt-cov-"));
  const hits = [];
  const cache = scheme.createCoverCache({ dir });
  await withServer(coverApi(hits), async (socketPath) => {
    const opts = { socketPath, token: "t", distDir: makeDist(), coverCache: cache };
    await (await scheme.handleRequest(new Request("kotoba://app/api/docs/d1/cover?v=5"), opts)).arrayBuffer();
    await (await scheme.handleRequest(new Request("kotoba://app/api/docs/d2/cover?v=1"), opts)).arrayBuffer();
    await (await scheme.handleRequest(new Request("kotoba://app/api/docs/d1/cover?v=6"), opts)).arrayBuffer();
    assert.deepEqual(fs.readdirSync(dir).sort(), ["d1-6.png", "d2-1.png"]);
    const plain = await scheme.handleRequest(new Request("kotoba://app/api/docs/d3/cover"), opts);
    assert.equal(plain.headers.get("cache-control"), "public, max-age=3600");
    await plain.arrayBuffer();
    assert.equal(fs.readdirSync(dir).length, 2);
  });
  const hits2 = [];
  const dir2 = fs.mkdtempSync(path.join(os.tmpdir(), "kt-cov-"));
  await withServer(coverApi(hits2, { status: 404, type: "application/json", body: Buffer.from("{}") }), async (socketPath) => {
    const res = await scheme.handleRequest(new Request("kotoba://app/api/docs/d1/cover?v=5"), { socketPath, distDir: makeDist(), coverCache: scheme.createCoverCache({ dir: dir2 }) });
    assert.equal(res.status, 404);
    await res.arrayBuffer();
    assert.equal(fs.existsSync(dir2) ? fs.readdirSync(dir2).length : 0, 0);
  });
});

test("cover cache: bodies over the size limit are served but not stored; memory LRU evicts", async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kt-cov-"));
  const big = Buffer.alloc(100, 1);
  const cache = scheme.createCoverCache({ dir, maxBytes: 50 });
  await cache.put("x", "1", "image/png", big);
  assert.deepEqual(fs.readdirSync(dir), []);
  const lru = scheme.createCoverCache({ dir, memBytes: 25 });
  await lru.put("a", "1", "image/png", Buffer.alloc(20, 1));
  await lru.put("b", "1", "image/png", Buffer.alloc(20, 2));
  fs.rmSync(path.join(dir, "a-1.png")); // gone from disk and (evicted) from memory
  assert.equal(await lru.get("a", "1"), null);
  assert.ok(await lru.get("b", "1"));
});

// --- upstream failure modes (the renderer's fetch must always settle) ---

test("proxyToSocket: upstream closing before any response gives a 502", async () => {
  const { EventEmitter } = require("node:events");
  const httpRequest = () => {
    const req = new EventEmitter();
    req.end = () => setImmediate(() => req.emit("close"));
    req.destroy = () => {};
    return req;
  };
  const res = await scheme.handleRequest(new Request("kotoba://app/api/docs/x"), { socketPath: "/s", token: "t", distDir: "/d", httpRequest });
  assert.equal(res.status, 502);
  assert.match(await res.text(), /closed before a response/);
});

test("proxyToSocket: a response aborted mid-body errors the body stream", async () => {
  const { EventEmitter } = require("node:events");
  const { Readable } = require("node:stream");
  const httpRequest = () => {
    const req = new EventEmitter();
    req.destroy = () => {};
    req.end = () => {
      const res = new Readable({ read() {} });
      res.statusCode = 200;
      res.statusMessage = "OK";
      res.headers = { "content-type": "application/json" };
      res.complete = false;
      setImmediate(() => {
        req.emit("response", res);
        res.push(Buffer.from('{"a":'));
        setImmediate(() => res.emit("aborted"));
      });
    };
    return req;
  };
  const res = await scheme.handleRequest(new Request("kotoba://app/api/docs/x"), { socketPath: "/s", token: "t", distDir: "/d", httpRequest });
  assert.equal(res.status, 200);
  await assert.rejects(res.text());
});

test("proxyToSocket: a healthy response is unaffected by the close handler", async () => {
  const { EventEmitter } = require("node:events");
  const { Readable } = require("node:stream");
  const httpRequest = () => {
    const req = new EventEmitter();
    req.destroy = () => {};
    req.end = () => {
      const res = Readable.from([Buffer.from("ok")]);
      res.statusCode = 200;
      res.statusMessage = "OK";
      res.headers = {};
      res.complete = true;
      setImmediate(() => {
        req.emit("response", res);
        res.on("end", () => req.emit("close"));
      });
    };
    return req;
  };
  const res = await scheme.handleRequest(new Request("kotoba://app/api/docs/x"), { socketPath: "/s", token: "t", distDir: "/d", httpRequest });
  assert.equal(res.status, 200);
  assert.equal(await res.text(), "ok");
});

test("handleRequest: the window can't call the backup routes that take a path", async () => {
  const opts = { socketPath: "/nowhere", token: "t", distDir: "/", httpRequest: () => assert.fail("reached the api") };
  for (const p of ["create", "inspect", "restore", "restore/", "%63reate", "create%2F", "%E0%A4%A"]) {
    const r = await scheme.handleRequest({ url: `kotoba://app/api/backup/${p}`, method: "POST", headers: new Headers() }, opts);
    assert.equal(r.status, 403, p);
  }
});

test("proxyToSocket: a reset while a body-less answer is drained isn't an unhandled error (#206)", async () => {
  const { EventEmitter } = require("node:events");
  const { PassThrough } = require("node:stream");
  let upstream;
  const httpRequest = () => {
    const req = new EventEmitter();
    req.destroy = () => {};
    req.end = () =>
      setImmediate(() => {
        upstream = Object.assign(new PassThrough(), { statusCode: 204, statusMessage: "No Content", headers: {} });
        req.emit("response", upstream);
      });
    return req;
  };
  const res = await scheme.handleRequest(new Request("kotoba://app/api/docs/x", { method: "DELETE" }), { socketPath: "/s", token: "t", distDir: "/d", httpRequest });
  assert.equal(res.status, 204);
  // What node:http does when the socket closes before the answer is complete.
  upstream.destroy(Object.assign(new Error("aborted"), { code: "ECONNRESET" }));
  await new Promise((r) => setImmediate(r));
});
