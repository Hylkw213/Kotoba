// Subnet enumerator for the dialer's discovery sweep: every other host of each
// private (RFC 1918) IPv4 subnet this machine is on, on up, non-internal,
// non-virtual interfaces (the phone can't be on a docker bridge or tailscale).
// A subnet wider than /24 is cut down to the /24 around our own address.
// Network keys ("192.168.1.0/24") name those (clamped) networks: the dialer
// remembers per phone which ones it was reached on and, outside pairing,
// sweeps/dials only networks it knows (privacy: an unknown café Wi-Fi never
// sees our long-lived cert). No `electron` import.
"use strict";

const os = require("node:os");

const EXCLUDED_IFACE = /^(docker|br-|veth|virbr|tun|tap|wg|proton|pvpn|tailscale|zt)/;

function isRfc1918(ip) {
  const p = ip.split(".").map(Number);
  if (p.length !== 4 || p.some((n) => !Number.isInteger(n) || n < 0 || n > 255)) return false;
  return p[0] === 10 || (p[0] === 172 && p[1] >= 16 && p[1] <= 31) || (p[0] === 192 && p[1] === 168);
}

const toInt = (ip) => ip.split(".").reduce((acc, n) => ((acc << 8) | Number(n)) >>> 0, 0);
const toIp = (n) => [n >>> 24, (n >>> 16) & 255, (n >>> 8) & 255, n & 255].join(".");

function prefixOf(netmask) {
  const m = toInt(netmask || "255.255.255.0");
  let bits = 0;
  for (let i = 31; i >= 0 && (m >>> i) & 1; i--) bits++;
  return bits;
}

// Our usable interface addresses: [{name, address, netmask}].
function privateAddrs(interfaces = os.networkInterfaces()) {
  const out = [];
  for (const [name, addrs] of Object.entries(interfaces)) {
    if (EXCLUDED_IFACE.test(name)) continue;
    for (const a of addrs || []) {
      const v4 = a.family === "IPv4" || /** @type {unknown} */ (a.family) === 4; // a number in some Node 18 releases
      if (v4 && !a.internal && isRfc1918(a.address)) out.push({ name, address: a.address, netmask: a.netmask || "255.255.255.0" });
    }
  }
  return out;
}

// The clamped (/24../30) network of an interface address: {net, prefix}.
function netOf(a) {
  const prefix = Math.max(24, Math.min(30, prefixOf(a.netmask)));
  const mask = (0xffffffff << (32 - prefix)) >>> 0;
  return { net: (toInt(a.address) & mask) >>> 0, prefix };
}

const keyOfNet = ({ net, prefix }) => `${toIp(net)}/${prefix}`;

function parseKey(key) {
  const m = /^(\d{1,3}(?:\.\d{1,3}){3})\/(\d{1,2})$/.exec(String(key));
  if (!m || !isRfc1918(m[1])) return null;
  const prefix = Number(m[2]);
  if (prefix < 8 || prefix > 30) return null;
  const mask = (0xffffffff << (32 - prefix)) >>> 0;
  return { net: (toInt(m[1]) & mask) >>> 0, prefix };
}

// The /24 key around an ip (how existing devices.json entries with only a
// last_ip are migrated), or null when it isn't a private IPv4 address.
function legacyNetKey(ip) {
  if (!isRfc1918(String(ip || ""))) return null;
  return keyOfNet({ net: (toInt(ip) & 0xffffff00) >>> 0, prefix: 24 });
}

// Network key of the local interface network `ip` belongs to, or null when we
// aren't on a network containing it.
function netKeyOf(ip, interfaces = os.networkInterfaces()) {
  if (!isRfc1918(String(ip || ""))) return null;
  const n = toInt(ip);
  for (const a of privateAddrs(interfaces)) {
    const { net, prefix } = netOf(a);
    const mask = (0xffffffff << (32 - prefix)) >>> 0;
    if (((n & mask) >>> 0) === net) return keyOfNet({ net, prefix });
  }
  return null;
}

// An interface network is allowed when a stored key covers it (same or wider
// network: a migrated /24 key also covers a /26 interface inside it).
function allowedBy(allowed, iface) {
  for (const key of allowed) {
    const k = parseKey(key);
    if (!k || k.prefix > iface.prefix) continue;
    const mask = (0xffffffff << (32 - k.prefix)) >>> 0;
    if (((iface.net & mask) >>> 0) === k.net) return true;
  }
  return false;
}

// Keys of the local networks (all of them, or only those covered by
// `allowedNets`) we are on right now.
function localNetKeys(interfaces = os.networkInterfaces(), allowedNets = null) {
  const out = new Set();
  for (const a of privateAddrs(interfaces)) {
    const n = netOf(a);
    if (!allowedNets || allowedBy(allowedNets, n)) out.add(keyOfNet(n));
  }
  return [...out];
}

// Every host address to sweep (no duplicates, never our own addresses).
// `allowedNets` (array of network keys) restricts the sweep to the interface
// networks those keys cover; null/undefined = every network; [] = none.
function subnetHosts(interfaces = os.networkInterfaces(), allowedNets = null) {
  const addrs = privateAddrs(interfaces);
  const own = new Set(addrs.map((a) => a.address));
  const out = new Set();
  for (const a of addrs) {
    const n = netOf(a);
    if (allowedNets && !allowedBy(allowedNets, n)) continue;
    const size = 2 ** (32 - n.prefix);
    for (let i = 1; i < size - 1; i++) {
      const ip = toIp((n.net + i) >>> 0);
      if (!own.has(ip)) out.add(ip);
    }
  }
  return [...out];
}

// Changes when the set of usable addresses/subnets changes (the dialer's
// "the network changed" trigger).
function networkSignature(interfaces = os.networkInterfaces()) {
  return privateAddrs(interfaces)
    .map((a) => `${a.name}|${a.address}|${a.netmask}`)
    .sort()
    .join(",");
}

module.exports = { subnetHosts, netKeyOf, legacyNetKey, localNetKeys, networkSignature, privateAddrs, isRfc1918, EXCLUDED_IFACE };
