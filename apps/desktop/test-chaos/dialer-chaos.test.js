// Chaos level 4 (desktop side): the dialer's socket pool against a fake
// phone over real TCP + TLS on 127.0.0.1 that misbehaves at random: it
// answers normally, swallows connections (accepts, never does TLS), resets
// them, uses sockets for requests, and vanishes (app closed) and comes back.
//
// Checked throughout: the pool never exceeds maxPerEndpoint. Checked after
// the storm: the dialer reconnects and keeps idleTarget idle sockets, and
// stop() closes every socket it made.
//
//   node --test test-chaos/        (CHAOS_SEED / CHAOS_SEEDS env)
// Not under test/, so `npm test` leaves it out.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const net = require("node:net");
const tls = require("node:tls");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const { EventEmitter } = require("node:events");

const { createDialer } = require("../src/phone/dialer");

function makeIdentity() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-dialer-chaos-"));
  const key = path.join(dir, "k.pem");
  const cert = path.join(dir, "c.pem");
  execFileSync("openssl", [
    "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
    "-subj", "/CN=Kotoba", "-days", "1", "-keyout", key, "-out", cert,
  ], { stdio: "ignore" });
  return { key: fs.readFileSync(key, "utf8"), cert: fs.readFileSync(cert, "utf8") };
}

function rngFrom(seed) {
  // mulberry32
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

// The phone: listens on a fixed port; `mode` decides what it does with new
// connections. Keeps every socket so the test can count and poke them.
function fakePhone(port, rng) {
  const phone = { mode: "normal", raw: new Set(), secured: new Set(), server: null };
  function onConn(sock) {
    phone.raw.add(sock);
    sock.on("error", () => {});
    sock.on("close", () => phone.raw.delete(sock));
    if (phone.mode === "blackhole") return; // accept, never speak TLS
    if (phone.mode === "reset") {
      setTimeout(() => sock.destroy(), Math.floor(rng() * 50));
      return;
    }
    const t = tls.connect({ socket: sock, ca: identity.cert, servername: "Kotoba" });
    t.on("error", () => {});
    t.on("secureConnect", () => phone.secured.add(t));
    t.on("close", () => phone.secured.delete(t));
  }
  phone.open = () =>
    new Promise((resolve, reject) => {
      phone.server = net.createServer(onConn);
      phone.server.once("error", reject);
      phone.server.listen(port, "127.0.0.1", resolve);
    });
  phone.close = () =>
    new Promise((resolve) => {
      for (const s of phone.raw) s.destroy();
      if (!phone.server) return resolve();
      phone.server.close(() => resolve());
      phone.server = null;
    });
  // Send one request on a random secured socket (the phone using the link).
  phone.request = () => {
    const socks = [...phone.secured];
    if (!socks.length) return false;
    const s = socks[Math.floor(rng() * socks.length)];
    s.write("GET /api/health HTTP/1.1\r\nHost: kotoba\r\n\r\n");
    return true;
  };
  phone.dropRandom = () => {
    const socks = [...phone.raw];
    if (socks.length) socks[Math.floor(rng() * socks.length)].destroy();
  };
  return phone;
}

async function freePort() {
  const s = net.createServer();
  await new Promise((r) => s.listen(0, "127.0.0.1", r));
  const { port } = s.address();
  await new Promise((r) => s.close(r));
  return port;
}

const identity = makeIdentity();
const base = Number(process.env.CHAOS_SEED || 1);
const count = Number(process.env.CHAOS_SEEDS || 10);
const MAX = 8;
const IDLE = 2;

for (let seed = base; seed < base + count; seed++) {
  test(`dialer pool survives a misbehaving phone, seed ${seed}`, async () => {
    const rng = rngFrom(seed);
    const port = await freePort();
    const phone = fakePhone(port, rng);
    await phone.open();

    const httpServer = new EventEmitter();
    // What server.js does with a secured socket: requests on it are "used",
    // and the first one authenticates the phone.
    const feed = (t) => {
      t.on("data", () => {
        httpServer.emit("request", { socket: t });
        httpServer.emit("kotoba:authed", t, "dev1");
      });
    };
    const devices = { list: () => [{ id: "dev1", last_ip: "127.0.0.1", last_port: port, known_nets: [] }], setAddress() {} };
    const dialer = createDialer({
      identity, devices, httpServer, feed,
      extraHosts: ["127.0.0.1"],
      enumerate: () => ["127.0.0.1"],
      interfaces: () => ({}),
      options: {
        ports: [port], knownMs: 40, knownConnectMs: 300, handshakeMs: 300, candidateWaitMs: 400,
        netPollMs: 1e9, unreachableSweepMs: 1e9, pairingSweepMs: 1e9, keepAliveMs: 1000,
        idleTarget: IDLE, maxPerEndpoint: MAX, sweepConnectMs: 300,
      },
    });
    const events = [];
    const violations = [];
    const check = (when) => {
      for (const ep of dialer.snapshot()) {
        const total = ep.idle + ep.used + ep.pending;
        if (total > MAX) violations.push(`${when}: ${total} sockets to ${ep.host}:${ep.port} (max ${MAX})`);
      }
    };
    dialer.start();

    for (let step = 0; step < 120; step++) {
      await sleep(Math.floor(rng() * 30));
      check(`step ${step}`);
      const r = rng();
      if (r < 0.15) {
        phone.mode = ["normal", "normal", "blackhole", "reset"][Math.floor(rng() * 4)];
        events.push(`mode=${phone.mode}`);
      } else if (r < 0.22) {
        if (phone.server) {
          await phone.close();
          events.push("phone gone");
        } else {
          await phone.open();
          events.push("phone back");
        }
      } else if (r < 0.32) {
        phone.dropRandom();
      } else if (r < 0.6) {
        phone.request();
      }
    }

    // Calm: the phone is there and behaves, and uses the link once.
    phone.mode = "normal";
    if (!phone.server) await phone.open();
    const why = () => `seed ${seed}, events ${events.join(" ")}, snapshot ${JSON.stringify(dialer.snapshot())}`;
    let ok = false;
    for (let i = 0; i < 100 && !ok; i++) {
      await sleep(30);
      check("calm");
      if (!dialer.isConnected("dev1")) phone.request();
      const ep = dialer.snapshot().find((e) => e.authed);
      ok = dialer.isConnected("dev1") && ep && ep.idle >= IDLE;
    }
    assert.ok(ok, `never reconnected with ${IDLE} idle sockets: ${why()}`);
    assert.deepEqual(violations, [], why());

    dialer.stop();
    let left = phone.raw.size;
    for (let i = 0; i < 50 && left > 0; i++) {
      await sleep(20);
      left = phone.raw.size;
    }
    assert.equal(left, 0, `stop() left ${left} socket(s) open to the phone: ${why()}`);
    await phone.close();
  });
}
