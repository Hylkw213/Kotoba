// The dialer: the desktop never listens, it connects OUT to the phone (which
// listens on 47800-47803 while its app is open; docs/phone-companion-plan.md,
// "v2 transport"). Each TCP connection is wrapped as a TLS *server* socket
// with the persistent identity cert and handed to the phone request handler
// (server.js feed()). The phone is the TLS client (it pins our fingerprint)
// and the HTTP client.
//
// Pool: per connected phone (an "endpoint" ip:port whose sockets
// authenticated a request) keep `idleTarget` (2) idle secured sockets, at most
// `maxPerEndpoint` (8) in all; a socket counts as used on its first HTTP
// request (the http server's "request" event) and a replacement is dialed at
// once; dead sockets are dropped (TCP keepalive notices vanished phones).
// A phone that sent nothing and acknowledged nothing for `silentMs` (60 s)
// is dropped too, every socket of it (src/phone/liveness.js, #257): keepalive
// never probes a socket that is busy sending, like the remote stream's pings.
//
// Discovery, while Kotoba runs and a phone is paired or pairing is on. Every
// dial hands our long-lived cert to whoever answers, so we only dial networks
// we have a reason to (privacy: no tracking across cafe/hotel Wi-Fi):
//   - every `knownMs` (3 s): per paired device, dial its last ip:port if not
//     connected, but only while that ip is inside a local interface network
//     we are on right now (and top the pool of connected ones up);
//   - subnet sweep (enumerate(allowedNets) hosts x ports, <= 64 connects in
//     flight, 400 ms connect timeout). While pairing is active it covers every
//     private subnet (allowedNets = null), on pairing and then every 2 s.
//     Otherwise (on start, on network change (interfaces polled every 10 s)
//     and at most every 2 min while a paired phone is unreachable) only the
//     subnets in the union of the paired devices' known_nets that we are on;
//     none = no sweep. A server that is open to a new phone (claim.js)
//     sweeps like pairing does, every 10 s; and a phone that asked for its
//     offer is dialed every second for a minute (follow), so tapping the
//     server pairs at once. Dev extra hosts (index.js withExtraHosts) are added by
//     enumerate() itself, so they are swept regardless.
// A swept socket that doesn't finish the TLS handshake (handshake timeout), or
// whose first request neither authenticates nor pairs, is closed and not
// retried until the next sweep.
// Everything (net, tls, timers, clocks) is injectable for tests. No
// `electron` import.
"use strict";

const nodeNet = require("node:net");
const nodeTls = require("node:tls");
const nodeOs = require("node:os");

const hostsMod = require("./hosts");
const livenessMod = require("./liveness");

const DEFAULTS = {
  ports: [47800, 47801, 47802, 47803],
  knownMs: 3000,
  pairingSweepMs: 2000,
  openSweepMs: 10000,
  followMs: 1000,
  followForMs: 60000,
  maxFollowed: 16,
  netPollMs: 10000,
  unreachableSweepMs: 120000,
  sweepConnectMs: 400,
  sweepConcurrency: 64,
  knownConnectMs: 2000,
  handshakeMs: 10000,
  candidateWaitMs: 15000, // how long an unauthenticated socket may wait for its first request
  idleTarget: 2,
  maxPerEndpoint: 8,
  keepAliveMs: 15000,
  liveCheckMs: 10000, // how often connected phones are checked for signs of life
  silentMs: 60000, // nothing received or acknowledged for this long: gone
};

function createDialer({
  identity,
  devices,
  httpServer, // the never-listening http.Server (for its "request" events)
  feed, // (tlsSocket) => void, hands a secured socket to the http server
  isPairing = () => false,
  isOpen = () => false, // open to a new phone without a code (claim.js)
  emit = /** @type {(event: Record<string, any>) => void} */ (() => {}),
  interfaces = () => nodeOs.networkInterfaces(),
  enumerate = (allowedNets) => hostsMod.subnetHosts(interfaces(), allowedNets),
  extraHosts = [], // dev hosts (e.g. 127.0.0.1) that count as "on a known network"
  net = nodeNet,
  tls = nodeTls,
  timers = /** @type {Record<string, Function>} */ ({}), // setTimeout, clearTimeout, setInterval, clearInterval
  options = {},
  now = Date.now,
}) {
  const o = { ...DEFAULTS, ...options };
  const liveness = livenessMod.createLiveness({ silentMs: o.silentMs, now });
  const T = {
    setTimeout: (/** @type {[() => void, number]} */ ...a) => unref(timers.setTimeout ? timers.setTimeout(...a) : setTimeout(...a)),
    clearTimeout: (h) => (timers.clearTimeout || clearTimeout)(h),
    setInterval: (/** @type {[() => void, number]} */ ...a) => unref(timers.setInterval ? timers.setInterval(...a) : setInterval(...a)),
    clearInterval: (h) => (timers.clearInterval || clearInterval)(h),
  };
  function unref(h) {
    if (h && typeof h.unref === "function") h.unref();
    return h;
  }

  let stopped = true;
  let sweeping = false;
  let sweepAgain = false;
  let searching = false;
  let netSig = "";
  const loops = {}; // known / pairing / net / unreachable interval handles
  const endpoints = new Map(); // "ip:port" -> { key, host, port, deviceId, authed, conns:Set }
  const connByTls = new Map(); // tls socket -> conn
  const allConns = new Set();
  const connected = new Set(); // device ids currently connected
  const followed = new Map(); // host -> until when (ms) it is dialed every second

  const keyOf = (host, port) => `${host}:${port}`;
  const wantDiscovery = () => devices.list().length > 0 || isPairing() || isOpen();

  function deviceConnected(id) {
    for (const ep of endpoints.values()) if (ep.deviceId === id && ep.authed && ep.conns.size > 0) return true;
    return false;
  }

  function refresh(deviceId) {
    if (stopped) return;
    if (deviceId) {
      const isUp = deviceConnected(deviceId);
      if (isUp && !connected.has(deviceId)) {
        connected.add(deviceId);
        liveness.touch(deviceId);
        emit({ type: "connected", deviceId });
      } else if (!isUp && connected.has(deviceId)) {
        connected.delete(deviceId);
        liveness.forget(deviceId);
        emit({ type: "disconnected", deviceId });
      }
    }
    updateSearching();
  }

  function computeSearching() {
    if (stopped) return false;
    return isPairing() || devices.list().some((d) => !connected.has(d.id));
  }

  function updateSearching() {
    const s = computeSearching();
    if (s !== searching) {
      searching = s;
      emit({ type: "searching", active: s });
    }
  }

  function cleanup(conn) {
    if (conn.closed) return;
    conn.closed = true;
    for (const h of Object.values(conn.timers)) T.clearTimeout(h);
    if (conn.tls) connByTls.delete(conn.tls);
    allConns.delete(conn);
    const ep = conn.ep;
    ep.conns.delete(conn);
    if (!ep.conns.size && endpoints.get(ep.key) === ep) endpoints.delete(ep.key);
    refresh(ep.deviceId);
    // An idle socket died on a live endpoint: replace it.
    if (conn.state === "idle" && ep.authed && ep.conns.size) topUp(ep);
  }

  function destroyConn(conn) {
    try {
      if (conn.tls) conn.tls.destroy();
    } catch {}
    try {
      if (conn.raw) conn.raw.destroy();
    } catch {}
    cleanup(conn);
  }

  // Opens one connection. Resolves once the TCP connect has settled (true =
  // connected); the TLS handshake carries on in the background.
  function dial(host, port, deviceId, connectMs) {
    return new Promise((resolve) => {
      if (stopped) return resolve(false);
      const key = keyOf(host, port);
      let ep = endpoints.get(key);
      if (!ep) {
        ep = { key, host, port, deviceId: deviceId || null, authed: false, conns: new Set() };
        endpoints.set(key, ep);
      }
      const conn = { ep, state: "connecting", raw: null, tls: null, timers: {}, closed: false };
      ep.conns.add(conn);
      allConns.add(conn);
      let settled = false;
      const settle = (v) => {
        if (!settled) {
          settled = true;
          resolve(v);
        }
      };
      let raw;
      try {
        raw = net.connect({ host, port });
      } catch {
        destroyConn(conn);
        return settle(false);
      }
      conn.raw = raw;
      conn.timers.connect = T.setTimeout(() => destroyConn(conn), connectMs);
      raw.once("connect", () => {
        T.clearTimeout(conn.timers.connect);
        settle(true);
        onTcp(conn);
      });
      raw.on("error", () => destroyConn(conn));
      raw.once("close", () => {
        settle(false);
        destroyConn(conn);
      });
    });
  }

  function onTcp(conn) {
    if (stopped || conn.closed) return destroyConn(conn);
    const raw = conn.raw;
    try {
      raw.setKeepAlive(true, o.keepAliveMs);
      raw.setNoDelay(true);
      conn.tls = new tls.TLSSocket(raw, { isServer: true, key: identity.key, cert: identity.cert, minVersion: "TLSv1.2" });
    } catch {
      return destroyConn(conn);
    }
    const t = conn.tls;
    conn.state = "handshaking";
    connByTls.set(t, conn);
    t.on("error", () => destroyConn(conn));
    t.once("close", () => destroyConn(conn));
    conn.timers.handshake = T.setTimeout(() => destroyConn(conn), o.handshakeMs);
    t.once("secure", () => onSecure(conn));
  }

  function onSecure(conn) {
    T.clearTimeout(conn.timers.handshake);
    if (stopped || conn.closed) return;
    conn.state = "idle";
    const ep = conn.ep;
    // A phone that finished the handshake pinned our cert; but until a request
    // authenticates it is only a candidate, and candidates don't wait forever.
    if (!ep.authed) conn.timers.wait = T.setTimeout(() => destroyConn(conn), o.candidateWaitMs);
    feed(conn.tls);
  }

  // The http server saw a request on this socket: it is no longer idle.
  function noteUsed(socket) {
    const conn = connByTls.get(socket);
    if (conn && conn.ep.authed && conn.ep.deviceId) liveness.touch(conn.ep.deviceId);
    if (!conn || conn.state !== "idle") return;
    conn.state = "used";
    T.clearTimeout(conn.timers.wait);
    if (conn.ep.authed) topUp(conn.ep);
  }

  // A request on this socket authenticated (or paired) as `deviceId`.
  function onAuthed(socket, deviceId) {
    const conn = connByTls.get(socket);
    if (!conn || conn.closed) return;
    const ep = conn.ep;
    const former = ep.deviceId;
    ep.deviceId = deviceId;
    ep.authed = true;
    followed.delete(ep.host);
    liveness.touch(deviceId);
    if (conn.state === "idle") conn.state = "used";
    for (const c of ep.conns) T.clearTimeout(c.timers.wait);
    try {
      let netKey = null;
      try {
        netKey = hostsMod.netKeyOf(ep.host, interfaces());
      } catch {}
      devices.setAddress(deviceId, ep.host, ep.port, netKey);
    } catch {}
    if (former && former !== deviceId) refresh(former);
    refresh(deviceId);
    topUp(ep);
  }

  function topUp(ep) {
    if (stopped || !ep.authed || endpoints.get(ep.key) !== ep) return;
    const idle = () => [...ep.conns].filter((c) => c.state === "idle" || c.state === "connecting" || c.state === "handshaking").length;
    while (idle() < o.idleTarget && ep.conns.size < o.maxPerEndpoint) dial(ep.host, ep.port, ep.deviceId, o.knownConnectMs);
  }

  // Is `ip` in a local interface network we are on right now (or a dev extra host)?
  function onLocalNet(ip) {
    if (extraHosts.includes(ip)) return true;
    try {
      return hostsMod.netKeyOf(ip, interfaces()) !== null;
    } catch {
      return false;
    }
  }

  // Which networks a sweep may cover: null = all (pairing), else the networks
  // our paired phones were reached on (possibly none: only extra hosts then).
  function allowedNets() {
    if (isPairing() || isOpen()) return null;
    const out = new Set();
    for (const d of devices.list()) for (const k of d.known_nets || []) out.add(k);
    return [...out];
  }

  function tick() {
    if (stopped) return;
    for (const d of devices.list()) {
      if (!d.last_ip || !d.last_port) continue;
      if (!onLocalNet(d.last_ip)) continue;
      const ep = endpoints.get(keyOf(d.last_ip, d.last_port));
      if (!ep) dial(d.last_ip, d.last_port, d.id, o.knownConnectMs);
      else if (ep.authed) topUp(ep);
    }
    updateSearching();
  }

  async function sweep() {
    if (stopped || !wantDiscovery()) return;
    if (sweeping) {
      sweepAgain = true;
      return;
    }
    sweeping = true;
    try {
      const targets = [];
      for (const host of enumerate(allowedNets())) for (const port of o.ports) targets.push({ host, port });
      let i = 0;
      const worker = async () => {
        while (!stopped && i < targets.length) {
          const t = targets[i++];
          if (endpoints.has(keyOf(t.host, t.port))) continue; // already talking to it
          await dial(t.host, t.port, null, o.sweepConnectMs);
        }
      };
      await Promise.all(Array.from({ length: Math.min(o.sweepConcurrency, targets.length) }, worker));
    } catch (err) {
      emit({ type: "error", code: "sweep_failed", message: err.message });
    } finally {
      sweeping = false;
    }
    if (sweepAgain && !stopped) {
      sweepAgain = false;
      return sweep();
    }
  }

  function networkChanged() {
    if (stopped) return;
    let sig;
    try {
      sig = hostsMod.networkSignature(interfaces());
    } catch {
      return;
    }
    if (sig === netSig) return;
    netSig = sig;
    sweep();
  }

  // Every `liveCheckMs`: a connected phone that has shown no sign of life
  // (liveness.js) for `silentMs` is gone; its sockets go too, the remote
  // stream's included, and the known loop redials it as usual.
  function checkAlive() {
    if (stopped) return;
    for (const id of [...connected]) {
      const conns = [];
      for (const ep of endpoints.values()) if (ep.deviceId === id && ep.authed) for (const c of ep.conns) if (c.raw && c.tls && !c.closed) conns.push(c);
      liveness.observe(id, conns);
      if (!liveness.silent(id)) continue;
      for (const ep of [...endpoints.values()]) {
        if (ep.deviceId !== id) continue;
        // Out of the map first, and no longer authed: cleanup() would
        // otherwise top it up with fresh dials as each socket goes.
        endpoints.delete(ep.key);
        ep.authed = false;
        for (const c of [...ep.conns]) destroyConn(c);
      }
      refresh(id);
    }
  }

  function unreachableSweep() {
    if (stopped) return;
    if (devices.list().some((d) => !connected.has(d.id))) sweep();
  }

  function startPairing() {
    if (stopped) return;
    if (loops.pairing) T.clearInterval(loops.pairing);
    loops.pairing = T.setInterval(() => {
      if (!isPairing()) {
        T.clearInterval(loops.pairing);
        loops.pairing = null;
        updateSearching();
        return;
      }
      sweep();
    }, o.pairingSweepMs);
    updateSearching();
    sweep();
  }

  // A phone at `host` was told our offer: it closes that connection and waits
  // for one it can pair on.
  function follow(host) {
    if (stopped || (followed.size >= o.maxFollowed && !followed.has(host))) return;
    followed.set(host, now() + o.followForMs);
  }

  function dialFollowed() {
    for (const [host, until] of followed) {
      if (now() >= until || !isOpen()) followed.delete(host);
      else for (const port of o.ports) if (!endpoints.has(keyOf(host, port))) dial(host, port, null, o.sweepConnectMs);
    }
  }

  function start() {
    if (!stopped) return;
    stopped = false;
    httpServer.on("request", onRequest);
    httpServer.on("kotoba:authed", onAuthed);
    try {
      netSig = hostsMod.networkSignature(interfaces());
    } catch {
      netSig = "";
    }
    loops.known = T.setInterval(tick, o.knownMs);
    loops.net = T.setInterval(networkChanged, o.netPollMs);
    loops.unreachable = T.setInterval(unreachableSweep, o.unreachableSweepMs);
    loops.open = T.setInterval(() => isOpen() && sweep(), o.openSweepMs);
    loops.follow = T.setInterval(dialFollowed, o.followMs);
    loops.alive = T.setInterval(checkAlive, o.liveCheckMs);
    tick();
    sweep();
    updateSearching();
  }

  function onRequest(req) {
    noteUsed(req.socket);
  }

  // Revoked: drop every socket to that phone and forget it (the known loop no
  // longer sees it in devices.json, so nothing dials it again).
  function forgetDevice(id) {
    for (const ep of [...endpoints.values()]) {
      if (ep.deviceId !== id) continue;
      for (const c of [...ep.conns]) destroyConn(c);
      endpoints.delete(ep.key);
    }
    connected.delete(id);
    liveness.forget(id);
    updateSearching();
  }

  function stop() {
    if (stopped) return;
    stopped = true;
    httpServer.removeListener("request", onRequest);
    httpServer.removeListener("kotoba:authed", onAuthed);
    for (const k of Object.keys(loops)) if (loops[k]) T.clearInterval(loops[k]);
    for (const c of [...allConns]) destroyConn(c);
    endpoints.clear();
    connByTls.clear();
    connected.clear();
    followed.clear();
    searching = false;
  }

  // Test/diagnostic view: [{host, port, deviceId, authed, idle, used, pending}].
  function snapshot() {
    return [...endpoints.values()].map((ep) => {
      const cs = [...ep.conns];
      return {
        host: ep.host,
        port: ep.port,
        deviceId: ep.deviceId,
        authed: ep.authed,
        idle: cs.filter((c) => c.state === "idle").length,
        used: cs.filter((c) => c.state === "used").length,
        pending: cs.filter((c) => c.state === "connecting" || c.state === "handshaking").length,
      };
    });
  }

  return {
    start,
    stop,
    startPairing,
    follow,
    forgetDevice,
    refresh: () => updateSearching(),
    sweep,
    isConnected: (id) => connected.has(id),
    searching: () => searching,
    snapshot,
    checkAlive,
  };
}

module.exports = { createDialer, DEFAULTS };
