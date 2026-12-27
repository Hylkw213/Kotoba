// The one-time pairing code behind the QR: 32 random bytes (base64url),
// valid 5 minutes (`ttlMs`: longer for scripts/phone-dev-server.js, whose
// code is compiled into the phone app), consumed by the first success. Guessing a 256-bit code is
// hopeless, so failed attempts never kill the code (a global failure limit
// would let one rogue LAN host cancel every pairing). Instead failures are
// counted per remote IP: an ip with MAX_FAILURES_PER_IP (20) failures is
// blocked (429) for the rest of this code's life while everyone else can
// still pair. The counts live with the code (dropped when it is created,
// cancelled, consumed or expires) and the map is capped. The server also
// rate-limits /pair per ip. At most one code exists at a time. No `electron`
// import.
"use strict";

const crypto = require("node:crypto");

const TTL_MS = 5 * 60 * 1000;
const MAX_FAILURES_PER_IP = 20;
const MAX_TRACKED_IPS = 1024; // bound on the per-ip failure map

function createPairingStore({ now = () => Date.now(), randomBytes = crypto.randomBytes, ttlMs = TTL_MS } = {}) {
  let current = null; // { code, expiresAt, failures: Map<ip, n> }

  function active() {
    if (current && now() >= current.expiresAt) current = null;
    return current;
  }

  // Replaces any earlier code. Returns { code, expiresAt } (epoch ms).
  function create() {
    current = { code: randomBytes(32).toString("base64url"), expiresAt: now() + ttlMs, failures: new Map() };
    return { code: current.code, expiresAt: current.expiresAt };
  }

  // Has this ip used up its failures for the live code?
  function blocked(ip) {
    const cur = active();
    return !!cur && (cur.failures.get(ip) || 0) >= MAX_FAILURES_PER_IP;
  }

  // True (and the code is consumed) only for the live code. `ip` is the
  // caller's remote address (failures are charged to it).
  function attempt(code, ip = "") {
    const cur = active();
    if (!cur) return false;
    const a = Buffer.from(String(code ?? ""));
    const b = Buffer.from(cur.code);
    if (a.length === b.length && crypto.timingSafeEqual(a, b)) {
      current = null;
      return true;
    }
    // Past the cap new ips are not tracked (the server's per-ip rate limit still applies).
    if (cur.failures.has(ip) || cur.failures.size < MAX_TRACKED_IPS) cur.failures.set(ip, (cur.failures.get(ip) || 0) + 1);
    return false;
  }

  function cancel() {
    current = null;
  }

  return { create, attempt, blocked, cancel, isActive: () => active() !== null };
}

module.exports = { createPairingStore, TTL_MS, MAX_FAILURES_PER_IP, MAX_TRACKED_IPS };
