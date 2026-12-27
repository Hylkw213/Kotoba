// How phones reach an always-on server (issue #166): they connect to it, at
// one TCP port. The desktop app doesn't use this: it opens no port and dials
// out instead (dialer.js, ADR 32). Same TLS and HTTP roles as there: we are
// the TLS server with the persistent identity cert, and every secured socket
// goes to the phone request handler (server.js feed()). It has the parts of
// the dialer's interface that PhoneService uses.
//
// The same port number on UDP answers a phone that asks the network who is
// there (DISCOVER) with our name and port, so nobody has to type an address.
// That answer is only a hint: what counts comes over TLS.
//
// Only private addresses (home network, VPN such as Tailscale) are served, so
// a router that forwards the port by mistake doesn't put this on the internet.
// A socket has `waitMs` to sign in, unless its phone already did on another
// one: phones keep idle sockets ready. No `electron` import.
"use strict";

const nodeDgram = require("node:dgram");
const nodeNet = require("node:net");
const nodeTls = require("node:tls");

const livenessMod = require("./liveness");

const DEFAULT_PORT = 47800;
const DISCOVER = "kotoba-server?";

const DEFAULTS = {
  handshakeMs: 10000,
  waitMs: 15000,
  keepAliveMs: 15000,
  liveCheckMs: 10000,
  silentMs: 60000,
  maxPerIp: 48,
  maxStrangers: 128, // sockets that haven't signed in, all addresses together
  answersPerS: 20,
};

const plainIp = (ip) => String(ip || "").replace(/^::ffff:/, "");

// Home networks, link-local, this machine, and 100.64.0.0/10 (Tailscale).
function isPrivate(ip) {
  const p = plainIp(ip).split(".").map(Number);
  if (p.length !== 4 || p.some((n) => !Number.isInteger(n) || n < 0 || n > 255)) return false;
  const [a, b] = p;
  return a === 10 || a === 127 || (a === 172 && b >= 16 && b <= 31) || (a === 192 && b === 168) || (a === 169 && b === 254) || (a === 100 && b >= 64 && b <= 127);
}

const portOf = (server) => /** @type {import("node:net").AddressInfo} */ (server.address()).port;

function createListener({
  identity,
  devices,
  httpServer,
  feed,
  name,
  port = DEFAULT_PORT,
  host = "0.0.0.0",
  emit = /** @type {(event: Record<string, any>) => void} */ (() => {}),
  options = {},
  now = Date.now,
}) {
  const o = { ...DEFAULTS, ...options };
  const liveness = livenessMod.createLiveness({ silentMs: o.silentMs, now });
  const conns = new Set(); // { raw, tls, ip, deviceId, timer, closed }
  const byTls = new Map();
  const connected = new Set(); // device ids
  let tcp = null;
  let udp = null;
  let alive = null;

  const of = (id) => [...conns].filter((c) => c.deviceId === id);

  function refresh(id) {
    if (!tcp || !id) return;
    const up = of(id).length > 0;
    if (up && !connected.has(id)) {
      connected.add(id);
      liveness.touch(id);
      emit({ type: "connected", deviceId: id });
    } else if (!up && connected.delete(id)) {
      liveness.forget(id);
      emit({ type: "disconnected", deviceId: id });
    }
  }

  function drop(c) {
    if (c.closed) return;
    c.closed = true;
    clearTimeout(c.timer);
    conns.delete(c);
    byTls.delete(c.tls);
    c.tls?.destroy();
    c.raw.destroy();
    refresh(c.deviceId);
  }

  function wait(c, ms, over) {
    clearTimeout(c.timer);
    c.timer = setTimeout(over, ms);
    c.timer.unref();
  }

  function waitForRequest(c) {
    wait(c, o.waitMs, () => {
      if ([...conns].some((x) => x.ip === c.ip && x.deviceId)) waitForRequest(c);
      else drop(c);
    });
  }

  function onSocket(raw) {
    raw.on("error", () => {});
    const ip = plainIp(raw.remoteAddress);
    let same = 0;
    let strangers = 0;
    for (const c of conns) {
      if (c.ip === ip) same++;
      if (!c.deviceId) strangers++;
    }
    const known = [...conns].some((c) => c.ip === ip && c.deviceId);
    if (!isPrivate(ip) || same >= o.maxPerIp || (!known && strangers >= o.maxStrangers)) return raw.destroy();
    const c = { raw, tls: null, ip, deviceId: null, timer: null, closed: false };
    conns.add(c);
    raw.once("close", () => drop(c));
    raw.setKeepAlive(true, o.keepAliveMs);
    raw.setNoDelay(true);
    c.tls = new nodeTls.TLSSocket(raw, { isServer: true, key: identity.key, cert: identity.cert, minVersion: "TLSv1.2" });
    byTls.set(c.tls, c);
    c.tls.on("error", () => drop(c));
    c.tls.once("close", () => drop(c));
    wait(c, o.handshakeMs, () => drop(c));
    c.tls.once("secure", () => {
      if (c.closed) return;
      waitForRequest(c);
      feed(c.tls);
    });
  }

  function onRequest(req) {
    const c = byTls.get(req.socket);
    if (!c) return;
    clearTimeout(c.timer); // server.js has its own limits from here
    if (c.deviceId) liveness.touch(c.deviceId);
  }

  function onAuthed(socket, deviceId) {
    const c = byTls.get(socket);
    if (!c || c.closed) return;
    const former = c.deviceId;
    c.deviceId = deviceId;
    liveness.touch(deviceId);
    try {
      devices.setAddress(deviceId, c.ip, null);
    } catch {}
    if (former !== deviceId) refresh(former);
    refresh(deviceId);
  }

  function checkAlive() {
    for (const id of [...connected]) {
      liveness.observe(id, of(id));
      if (liveness.silent(id)) for (const c of of(id)) drop(c);
    }
  }

  // Rejects when the port is taken. Being found is only a convenience, so a
  // UDP port that is taken is reported and nothing more.
  async function start() {
    if (tcp) return;
    const server = nodeNet.createServer(onSocket);
    await /** @type {Promise<void>} */ (new Promise((resolve, reject) => {
      server.once("error", reject);
      server.listen({ port, host }, () => {
        server.off("error", reject);
        resolve();
      });
    }));
    server.on("error", (/** @type {NodeJS.ErrnoException} */ err) => emit({ type: "error", code: err.code, message: err.message }));
    tcp = server;
    httpServer.on("request", onRequest);
    httpServer.on("kotoba:authed", onAuthed);
    alive = setInterval(checkAlive, o.liveCheckMs);
    alive.unref();
    await answerDiscovery(portOf(server));
  }

  function answerDiscovery(at) {
    const answer = Buffer.from(JSON.stringify({ kotoba: 1, id: identity.desktopId, name, port: at }));
    const socket = nodeDgram.createSocket("udp4");
    let second = 0;
    let answers = 0;
    socket.on("message", (msg, from) => {
      if (msg.toString() !== DISCOVER || !isPrivate(from.address)) return;
      const s = Math.floor(now() / 1000);
      if (s !== second) [second, answers] = [s, 0];
      if (++answers <= o.answersPerS) socket.send(answer, from.port, from.address, () => {});
    });
    return /** @type {Promise<void>} */ (new Promise((resolve) => {
      socket.on("error", (err) => {
        emit({ type: "error", code: "discovery_failed", message: err.message });
        resolve();
      });
      socket.bind(at, host, resolve);
      udp = socket;
    }));
  }

  function stop() {
    if (!tcp) return;
    const server = tcp;
    tcp = null;
    clearInterval(alive);
    httpServer.removeListener("request", onRequest);
    httpServer.removeListener("kotoba:authed", onAuthed);
    server.close();
    try {
      udp?.close();
    } catch {}
    udp = null;
    for (const c of [...conns]) drop(c);
    connected.clear();
  }

  return {
    start,
    stop,
    port: () => (tcp ? portOf(tcp) : null),
    forgetDevice(id) {
      for (const c of of(id)) drop(c);
      connected.delete(id);
      liveness.forget(id);
    },
    refresh() {},
    isConnected: (id) => connected.has(id),
    searching: () => false,
  };
}

module.exports = { createListener, isPrivate, DEFAULT_PORT, DISCOVER };
