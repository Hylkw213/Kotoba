"use strict";
// Liveness of a connected phone (#257): a vanished phone must be dropped
// within about a minute, one that is alive but quiet (or busy downloading)
// never.
const test = require("node:test");
const assert = require("node:assert/strict");
const net = require("node:net");
const tls = require("node:tls");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { createLiveness } = require("../src/phone/liveness");

// A raw socket's counters, as the dialer reads them.
function fakeSock() {
  return { bytesRead: 0, bytesWritten: 0, _handle: { writeQueueSize: 0 } };
}

function clocked() {
  const clock = { t: 0 };
  const l = createLiveness({ silentMs: 60_000, now: () => clock.t });
  return { clock, l };
}

test("liveness: bytes received keep a phone alive; a ping trickle to a vanished one doesn't", () => {
  const { clock, l } = clocked();
  const sse = fakeSock();
  const poll = fakeSock();
  const socks = [{ raw: sse }, { raw: poll }];
  l.observe("p", socks); // the clock starts
  // alive: the inbox long-poll comes every 25 s, the api pings the stream
  for (let t = 10_000; t <= 300_000; t += 10_000) {
    clock.t = t;
    sse.bytesWritten += 13;
    if (t % 25_000 < 10_000) poll.bytesRead += 400;
    l.observe("p", socks);
    assert.equal(l.silent("p"), false, `t=${t}`);
  }
  // Wi-Fi off: the pings still go into the kernel, nothing comes back
  const off = clock.t;
  for (let t = off + 10_000; t <= off + 60_000; t += 10_000) {
    clock.t = t;
    sse.bytesWritten += 13;
    l.observe("p", socks);
    assert.equal(l.silent("p"), false, "not before silentMs");
  }
  clock.t = off + 70_000;
  sse.bytesWritten += 13;
  l.observe("p", socks);
  assert.equal(l.silent("p"), true);
});

test("liveness: a download the phone is receiving keeps it alive though it sends nothing; one it stopped taking doesn't", () => {
  const { clock, l } = clocked();
  const dl = fakeSock();
  const socks = [{ raw: dl, tls: { writableLength: 0, _handle: { writeQueueSize: 0 } } }];
  l.observe("p", socks);
  // 5 minutes of download: the send buffer is full at each look (something
  // queued) and the kernel took ~3 MB more since the previous one
  for (let t = 10_000; t <= 300_000; t += 10_000) {
    clock.t = t;
    dl.bytesWritten += 3e6 + 65536;
    dl._handle.writeQueueSize = 65536;
    l.observe("p", socks);
    assert.equal(l.silent("p"), false, `t=${t}`);
  }
  // the phone vanished: still backed up, the kernel takes nothing more
  const off = clock.t;
  for (let t = off + 10_000; t <= off + 70_000; t += 10_000) {
    clock.t = t;
    l.observe("p", socks);
  }
  assert.equal(l.silent("p"), true);
});

test("liveness: progress that wasn't backed up proves nothing (a dead peer's send buffer still takes small writes)", () => {
  const { clock, l } = clocked();
  const s = fakeSock();
  l.observe("p", [{ raw: s }]);
  for (let t = 10_000; t <= 70_000; t += 10_000) {
    clock.t = t;
    s.bytesWritten += 200_000; // taken by the kernel at once: never queued
    l.observe("p", [{ raw: s }]);
  }
  assert.equal(l.silent("p"), true);
});

test("liveness: touch (a request, an authentication) resets the clock; forget clears it", () => {
  const { clock, l } = clocked();
  l.touch("p");
  clock.t = 59_000;
  assert.equal(l.silent("p"), false);
  clock.t = 61_000;
  assert.equal(l.silent("p"), true);
  l.touch("p");
  assert.equal(l.silent("p"), false);
  l.forget("p");
  clock.t = 1e9;
  assert.equal(l.silent("p"), false); // unknown: never "silent"
});

// The counters behave as liveness.js assumes on a real TLS socket made the
// way the dialer makes it (a raw socket wrapped as a TLS server).
test("liveness: on a real TLS socket, a reading peer counts as alive and a stalled one doesn't", async (t) => {
  const identity = await require("../src/phone/identity").loadOrCreate({ phoneDir: fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-live-")) });
  let phoneSide;
  const srv = net.createServer((s) => {
    const c = tls.connect({ socket: s, rejectUnauthorized: false });
    c.on("error", () => {});
    phoneSide = { raw: s, tls: c };
    c.on("data", () => {});
  });
  await new Promise((r) => srv.listen(0, "127.0.0.1", r));
  t.after(() => srv.close());
  const raw = net.connect(srv.address().port, "127.0.0.1");
  await new Promise((r) => raw.once("connect", r));
  const ts = new tls.TLSSocket(raw, { isServer: true, key: identity.key, cert: identity.cert });
  ts.on("error", () => {});
  await new Promise((r) => ts.once("secure", r));
  t.after(() => ts.destroy());

  const clock = { t: 0 };
  const l = createLiveness({ silentMs: 3000, now: () => clock.t });
  const socks = [{ raw, tls: ts }];
  const chunk = Buffer.alloc(1 << 20);
  let writing = true;
  const pump = () => {
    while (writing && ts.write(chunk));
    if (writing) ts.once("drain", pump);
  };
  pump();
  const tick = async () => {
    await new Promise((r) => setTimeout(r, 150));
    clock.t += 1000;
    l.observe("p", socks);
  };
  l.observe("p", socks);
  for (let i = 0; i < 6; i++) await tick(); // the phone reads: 6 "s" of download
  assert.equal(l.silent("p"), false, "a reading phone is alive");
  // the phone stops reading (as if gone): its buffers fill, ours back up
  phoneSide.tls.pause();
  phoneSide.raw.pause();
  for (let i = 0; i < 10; i++) await tick();
  assert.equal(l.silent("p"), true, "a phone that takes nothing is gone");
  writing = false;
});
