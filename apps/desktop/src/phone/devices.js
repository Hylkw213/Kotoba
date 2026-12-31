// Paired phones, in <phoneDir>/devices.json (0600). Each device has a random
// secret; only its SHA-256 is stored, and verification compares hashes with
// timingSafeEqual. Also remembers where each phone was reached: last_ip/
// last_port and `known_nets` (<= 8 most recent network keys such as
// "192.168.1.0/24", newest last; the dialer only sweeps/dials those outside
// pairing) and `net_addrs`, the address it had on each of them. Entries from before known_nets existed get the /24 of last_ip on
// load. No `electron` import.
"use strict";

const crypto = require("node:crypto");
const nodeFs = require("node:fs");
const path = require("node:path");

const { ensureDir, writePrivate } = require("./identity");
const { legacyNetKey } = require("./hosts");

const MAX_NETS = 8;

const sha256 = (s) => crypto.createHash("sha256").update(s).digest();

// Where to look for a phone: [{ ip, port }], the last place first.
function addresses(ip, port, netAddrs) {
  const out = ip && port ? [{ ip, port }] : [];
  for (const a of Object.values(netAddrs || {})) if (a && a.ip && a.port && !out.some((x) => x.ip === a.ip)) out.push({ ip: a.ip, port: a.port });
  return out;
}

/** @param {{ phoneDir: string, fs?: typeof nodeFs, now?: () => number }} options */
function createDevices({ phoneDir, fs = nodeFs, now = () => Date.now() }) {
  const file = path.join(phoneDir, "devices.json");

  // In-memory copy so verify() doesn't hit the disk per request; only this
  // process writes the file, and every write replaces the cache.
  let cache = null;

  function load() {
    if (cache) return cache;
    try {
      const list = JSON.parse(fs.readFileSync(file, "utf8"));
      cache = Array.isArray(list) ? list : [];
      for (const d of cache) {
        if (!Array.isArray(d.known_nets)) {
          const k = legacyNetKey(d.last_ip);
          d.known_nets = k ? [k] : [];
        }
      }
    } catch {
      cache = [];
    }
    return cache;
  }

  // Callers get a copy so they can mutate freely before write().
  function read() {
    return structuredClone(load());
  }

  function write(list) {
    ensureDir(fs, phoneDir);
    cache = null; // invalidate first: a failed write must not leave a stale cache
    writePrivate(fs, file, JSON.stringify(list, null, 2));
    cache = structuredClone(list);
  }

  // Returns { id, secret }; the secret is shown to the phone once and never stored.
  function pair(name) {
    const id = crypto.randomBytes(12).toString("hex");
    const secret = crypto.randomBytes(32).toString("base64url");
    const list = read();
    const stamp = new Date(now()).toISOString();
    list.push({ id, name: String(name || "Phone").slice(0, 100), secret_sha256: sha256(secret).toString("hex"), paired_at: stamp, last_seen_at: null });
    write(list);
    return { id, secret };
  }

  // `bearer` is the Authorization header value; resolves the device record or null.
  function verify(bearer) {
    const m = /^Bearer ([^.\s]+)\.(\S+)$/.exec(bearer || "");
    if (!m) return null;
    const device = load().find((d) => d.id === m[1]);
    // Hash the presented secret even for an unknown id so timing doesn't tell which ids exist.
    const given = sha256(m[2]);
    const want = device ? Buffer.from(device.secret_sha256, "hex") : Buffer.alloc(32);
    const ok = want.length === given.length && crypto.timingSafeEqual(given, want);
    return ok && device ? device : null;
  }

  function revoke(id) {
    const list = read();
    const next = list.filter((d) => d.id !== id);
    if (next.length === list.length) return false;
    write(next);
    return true;
  }

  function list() {
    return read().map(({ id, name, paired_at, last_seen_at, last_ip, last_port, known_nets, net_addrs }) => ({
      id,
      name,
      paired_at,
      last_seen_at,
      last_ip: last_ip ?? null,
      last_port: last_port ?? null,
      known_nets: known_nets || [],
      addresses: addresses(last_ip, last_port, net_addrs),
    }));
  }

  function touch(id) {
    const all = read();
    const d = all.find((x) => x.id === id);
    if (!d) return;
    d.last_seen_at = new Date(now()).toISOString();
    write(all);
  }

  // Last address we reached this phone at (after an authenticated request on
  // a dialed socket), plus the network it was on (`netKey`, optional; kept
  // deduplicated, newest last, at most MAX_NETS). No write when nothing changed.
  function setAddress(id, ip, port, netKey = null) {
    const all = read();
    const d = all.find((x) => x.id === id);
    if (!d) return false;
    const nets = (d.known_nets || []).filter((k) => k !== netKey);
    if (netKey) nets.push(netKey);
    const known_nets = nets.slice(-MAX_NETS);
    const net_addrs = Object.fromEntries(Object.entries({ ...d.net_addrs, ...(netKey && { [netKey]: { ip, port } }) }).filter(([k]) => known_nets.includes(k)));
    const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
    if (d.last_ip === ip && d.last_port === port && same(known_nets, d.known_nets || []) && same(net_addrs, d.net_addrs || {})) return false;
    d.last_ip = ip;
    d.last_port = port;
    d.known_nets = known_nets;
    d.net_addrs = net_addrs;
    write(all);
    return true;
  }

  return { pair, verify, revoke, list, touch, setAddress };
}

module.exports = { createDevices };
