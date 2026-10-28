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
  const spa = await scheme.handleRequest(new Request("kotoba://app/doc/123"), opts);
  assert.equal(await spa.text(), "<html>app</html>");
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
