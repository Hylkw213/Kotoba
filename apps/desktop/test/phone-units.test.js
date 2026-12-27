"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { loadOrCreate } = require("../src/phone/identity");
const { createDevices } = require("../src/phone/devices");
const { createPairingStore, TTL_MS } = require("../src/phone/pairing");
const { subnetHosts, networkSignature } = require("../src/phone/hosts");
const { createInbox } = require("../src/phone/inbox");
const { pairingUri } = require("../src/phone/qr");

const tmp = () => fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-phone-"));
const mode = (f) => fs.statSync(f).mode & 0o777;

test("identity: created once, persisted 0600, fingerprint is sha256 of cert DER", async () => {
  const dir = path.join(tmp(), "phone");
  const a = await loadOrCreate({ phoneDir: dir });
  const b = await loadOrCreate({ phoneDir: dir });
  assert.equal(a.desktopId, b.desktopId);
  assert.equal(a.fingerprint, b.fingerprint);
  assert.match(a.fingerprint, /^[0-9a-f]{64}$/);
  assert.equal(a.fingerprint, crypto.createHash("sha256").update(new crypto.X509Certificate(a.cert).raw).digest("hex"));
  assert.equal(new crypto.X509Certificate(a.cert).subject, "CN=Kotoba");
  assert.equal(new crypto.X509Certificate(a.cert).publicKey.asymmetricKeyType, "ec");
  assert.equal(mode(path.join(dir, "identity.json")), 0o600);
  assert.equal(mode(dir), 0o700);
});

test("devices: pair, verify, wrong secret, revoke, touch, file mode", () => {
  const dir = tmp();
  const devices = createDevices({ phoneDir: dir });
  const { id, secret } = devices.pair("Pixel 8");
  assert.equal(devices.verify(`Bearer ${id}.${secret}`).id, id);
  assert.equal(devices.verify(`Bearer ${id}.nope`), null);
  assert.equal(devices.verify(`Bearer other.${secret}`), null);
  assert.equal(devices.verify(undefined), null);
  assert.equal(devices.verify(`Basic ${id}.${secret}`), null);
  assert.equal(mode(path.join(dir, "devices.json")), 0o600);
  assert.ok(!fs.readFileSync(path.join(dir, "devices.json"), "utf8").includes(secret));
  assert.equal(devices.list()[0].last_seen_at, null);
  devices.touch(id);
  assert.ok(devices.list()[0].last_seen_at);
  assert.equal(devices.revoke(id), true);
  assert.equal(devices.verify(`Bearer ${id}.${secret}`), null);
  assert.equal(devices.revoke(id), false);
  assert.deepEqual(devices.list(), []);
});

test("pairing: one-time, expires after 5 minutes", () => {
  let t = 1000;
  const store = createPairingStore({ now: () => t });
  const { code, expiresAt } = store.create();
  assert.equal(expiresAt, 1000 + TTL_MS);
  assert.equal(store.attempt(code), true);
  assert.equal(store.attempt(code), false); // consumed
  const second = store.create();
  t += TTL_MS;
  assert.equal(store.attempt(second.code), false); // expired
});

test("pairing: ttlMs makes a code last longer (phone-dev-server.js)", () => {
  let t = 1000;
  const store = createPairingStore({ now: () => t, ttlMs: 2 * TTL_MS });
  const { code, expiresAt } = store.create();
  assert.equal(expiresAt, 1000 + 2 * TTL_MS);
  t += TTL_MS + 1;
  assert.equal(store.attempt(code), true);
  store.create();
  t += 2 * TTL_MS;
  assert.equal(store.isActive(), false);
});

test("pairing: failures are per ip; one ip is blocked at 20, the code stays valid for others", () => {
  const store = createPairingStore();
  const { code } = store.create();
  for (let i = 0; i < 19; i++) assert.equal(store.attempt("wrong", "10.0.0.9"), false);
  assert.equal(store.blocked("10.0.0.9"), false);
  assert.equal(store.attempt("wrong", "10.0.0.9"), false);
  assert.equal(store.blocked("10.0.0.9"), true);
  assert.equal(store.blocked("10.0.0.10"), false);
  assert.equal(store.isActive(), true);
  for (let i = 0; i < 5000; i++) store.attempt("wrong", "10.0.0.9"); // no global kill
  assert.equal(store.isActive(), true);
  assert.equal(store.attempt(code, "10.0.0.10"), true);
  assert.equal(store.blocked("10.0.0.9"), false); // consumed: counts dropped
});

test("pairing: a new code starts with clean per-ip counts; the map is bounded", () => {
  const store = createPairingStore();
  store.create();
  for (let i = 0; i < 20; i++) store.attempt("x", "1.1.1.1");
  assert.equal(store.blocked("1.1.1.1"), true);
  store.create();
  assert.equal(store.blocked("1.1.1.1"), false);
  for (let i = 0; i < 3000; i++) for (let j = 0; j < 20; j++) store.attempt("x", `ip${i}`);
  assert.equal(store.blocked("ip0"), true);
  assert.equal(store.blocked("ip2999"), false); // not tracked past the cap
});

test("pairing: cancel", () => {
  const store = createPairingStore();
  const { code } = store.create();
  store.cancel();
  assert.equal(store.attempt(code), false);
});

test("hosts: subnet enumerator: private /24s of real interfaces, never ourselves", () => {
  const v4 = (address, netmask = "255.255.255.0", internal = false) => ({ address, netmask, family: "IPv4", internal });
  const ifaces = {
    lo: [v4("127.0.0.1", "255.0.0.0", true)],
    wlan0: [v4("192.168.1.20"), { address: "fe80::1", family: "IPv6", internal: false }],
    eth0: [v4("10.0.0.5", "255.255.0.0")], // wider than /24: cut to the /24 around us
    pub: [v4("8.8.8.8")],
    docker0: [v4("172.17.0.1")],
    "br-abc": [v4("172.18.0.1")],
    tailscale0: [v4("10.64.0.1")],
    wg0: [v4("10.1.1.1")],
    protonvpn: [v4("10.2.0.2")],
    veth12: [v4("172.19.0.2")],
    virbr0: [v4("192.168.122.1")],
    tun0: [v4("10.8.0.2")],
    ztabc: [v4("192.168.191.1")],
    small: [v4("172.16.4.9", "255.255.255.248")], // /29: 172.16.4.8-15
  };
  const hosts = subnetHosts(ifaces);
  assert.ok(hosts.includes("192.168.1.1") && hosts.includes("192.168.1.254") && hosts.includes("192.168.1.19"));
  assert.ok(!hosts.includes("192.168.1.20") && !hosts.includes("192.168.1.0") && !hosts.includes("192.168.1.255"));
  assert.ok(hosts.includes("10.0.0.6") && !hosts.includes("10.0.0.5") && !hosts.includes("10.0.1.1"));
  assert.deepEqual(hosts.filter((h) => h.startsWith("172.16.4.")), ["172.16.4.10", "172.16.4.11", "172.16.4.12", "172.16.4.13", "172.16.4.14"]);
  for (const bad of ["8.8.8.", "172.17.", "172.18.", "10.64.", "10.1.1.", "10.2.0.", "172.19.", "192.168.122.", "10.8.0.", "192.168.191.", "127."]) {
    assert.ok(!hosts.some((h) => h.startsWith(bad)), bad);
  }
  assert.equal(new Set(hosts).size, hosts.length);
  assert.equal(networkSignature(ifaces), networkSignature({ ...ifaces, docker0: [v4("172.17.0.99")] }));
  assert.notEqual(networkSignature(ifaces), networkSignature({ ...ifaces, wlan0: [v4("192.168.2.20")] }));
});

test("qr: v2 uri has no hosts or port", () => {
  const uri = pairingUri({ desktopId: "id1", name: "my pc", fingerprint: "ab", code: "c0de" });
  assert.equal(uri, "kotoba-pair:?v=2&id=id1&name=my%20pc&fp=ab&code=c0de");
});

test("devices: setAddress records last ip/port, no-op when unchanged", () => {
  const dir = tmp();
  const devices = createDevices({ phoneDir: dir });
  const { id } = devices.pair("A");
  assert.equal(devices.list()[0].last_ip, null);
  assert.equal(devices.setAddress(id, "192.168.1.9", 47800), true);
  assert.equal(devices.setAddress(id, "192.168.1.9", 47800), false);
  assert.equal(devices.list()[0].last_ip, "192.168.1.9");
  assert.equal(devices.list()[0].last_port, 47800);
  assert.equal(createDevices({ phoneDir: dir }).list()[0].last_ip, "192.168.1.9");
});

test("inbox: withdraw takes an export from every device, exportIds lists the waiting ones", () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-inbox-"));
  const inbox = createInbox({ phoneDir: dir });
  const item = (exportId) => ({ exportId, docId: "d1", title: "T", format: "m4b", sizeBytes: 1 });
  inbox.add("a", item("e1"));
  inbox.add("a", item("e2"));
  inbox.add("b", item("e1"));
  assert.deepEqual(inbox.exportIds().sort(), ["e1", "e2"]);
  assert.deepEqual(inbox.withdraw("e1").sort(), ["a", "b"]);
  assert.deepEqual(inbox.withdraw("e1"), []);
  assert.deepEqual(inbox.list("a").map((i) => i.export_id), ["e2"]);
  assert.equal(inbox.pending("b"), 0);
  // persisted: a fresh inbox reads the same
  assert.deepEqual(createInbox({ phoneDir: dir }).exportIds(), ["e2"]);
});

test("inbox: persisted 0600, dedupes, ack removes, clear drops, wait wakes", async () => {
  const dir = path.join(tmp(), "phone");
  const inbox = createInbox({ phoneDir: dir });
  const it = { exportId: "e1", docId: "d1", title: "T", format: "m4b", sizeBytes: 10 };
  const w = inbox.wait("dev", 5000);
  assert.equal(inbox.add("dev", it), 1);
  const woke = await w.promise;
  assert.equal(woke[0].export_id, "e1");
  assert.deepEqual(Object.keys(woke[0]).sort(), ["doc_id", "export_id", "format", "id", "queued_at", "size_bytes", "title"]);
  assert.equal(inbox.add("dev", it), 1);
  assert.equal(mode(path.join(dir, "inbox.json")), 0o600);
  assert.equal(createInbox({ phoneDir: dir }).list("dev").length, 1);
  assert.equal((await inbox.wait("dev", 5000).promise).length, 1); // immediate
  assert.equal(inbox.ack("dev", [woke[0].id]), 0);
  assert.deepEqual(await inbox.wait("dev", 20).promise, []);
  inbox.add("dev", it);
  inbox.clear("dev");
  assert.deepEqual(inbox.list("dev"), []);
});

test("devices: verify is served from memory, writes invalidate", () => {
  const nodeFs = require("node:fs");
  let reads = 0;
  const fs = { ...nodeFs, readFileSync: (...a) => (reads++, nodeFs.readFileSync(...a)) };
  const dir = nodeFs.mkdtempSync(require("node:path").join(require("node:os").tmpdir(), "kotoba-dev-"));
  const devices = createDevices({ phoneDir: dir, fs });
  const { id, secret } = devices.pair("A");
  const before = reads;
  for (let i = 0; i < 5; i++) assert.ok(devices.verify(`Bearer ${id}.${secret}`));
  assert.equal(reads, before);
  devices.revoke(id);
  assert.equal(devices.verify(`Bearer ${id}.${secret}`), null);
});

test("parseExtraHosts / withExtraHosts add dev sweep targets", () => {
  const { parseExtraHosts, withExtraHosts } = require("../src/phone");
  assert.deepEqual(parseExtraHosts(" 127.0.0.1, ,10.0.2.2,bad host!"), ["127.0.0.1", "10.0.2.2"]);
  assert.deepEqual(parseExtraHosts(undefined), []);
  const d = withExtraHosts({ enumerate: () => ["192.168.1.5", "127.0.0.1"] }, ["127.0.0.1"]);
  assert.deepEqual(d.enumerate(), ["127.0.0.1", "192.168.1.5"]);
});

const v4 = (address, netmask = "255.255.255.0") => ({ address, netmask, family: "IPv4", internal: false });

test("hosts: netKeyOf / localNetKeys / subnetHosts with allowed networks", () => {
  const { netKeyOf, localNetKeys, legacyNetKey } = require("../src/phone/hosts");
  const ifaces = { wlan0: [v4("192.168.1.20")], eth0: [v4("10.0.0.5", "255.255.0.0")], small: [v4("172.16.4.9", "255.255.255.248")] };
  assert.equal(netKeyOf("192.168.1.77", ifaces), "192.168.1.0/24");
  assert.equal(netKeyOf("10.0.0.200", ifaces), "10.0.0.0/24");
  assert.equal(netKeyOf("172.16.4.12", ifaces), "172.16.4.8/29");
  assert.equal(netKeyOf("192.168.2.1", ifaces), null);
  assert.equal(netKeyOf("127.0.0.1", ifaces), null);
  assert.equal(legacyNetKey("192.168.7.9"), "192.168.7.0/24");
  assert.equal(legacyNetKey("8.8.8.8"), null);
  assert.deepEqual(localNetKeys(ifaces, ["192.168.1.0/24", "192.168.9.0/24"]), ["192.168.1.0/24"]);
  assert.deepEqual(subnetHosts(ifaces, []), []);
  const only = subnetHosts(ifaces, ["192.168.1.0/24"]);
  assert.ok(only.length === 253 && only.every((h) => h.startsWith("192.168.1.")));
  // a migrated /24 key covers a narrower interface network inside it
  assert.deepEqual(subnetHosts(ifaces, ["172.16.4.0/24"]), subnetHosts({ small: ifaces.small }));
  assert.ok(subnetHosts(ifaces, null).length > only.length);
});

test("devices: known_nets recorded, deduped, capped at 8; legacy last_ip migrates", () => {
  const dir = tmp();
  const devices = createDevices({ phoneDir: dir });
  const { id } = devices.pair("A");
  assert.deepEqual(devices.list()[0].known_nets, []);
  assert.equal(devices.setAddress(id, "192.168.1.9", 47800, "192.168.1.0/24"), true);
  assert.equal(devices.setAddress(id, "192.168.1.9", 47800, "192.168.1.0/24"), false);
  for (let i = 2; i < 12; i++) devices.setAddress(id, `192.168.${i}.9`, 47800, `192.168.${i}.0/24`);
  devices.setAddress(id, "192.168.5.9", 47800, "192.168.5.0/24"); // re-seen: moves to newest
  const nets = createDevices({ phoneDir: dir }).list()[0].known_nets;
  assert.equal(nets.length, 8);
  assert.equal(nets[7], "192.168.5.0/24");
  assert.equal(new Set(nets).size, 8);
  assert.ok(!nets.includes("192.168.1.0/24"));
  // legacy file: no known_nets
  const dir2 = tmp();
  fs.writeFileSync(path.join(dir2, "devices.json"), JSON.stringify([{ id: "old", name: "P", secret_sha256: "00", last_ip: "192.168.3.44", last_port: 47800 }, { id: "new", name: "Q", secret_sha256: "00" }]));
  const l = createDevices({ phoneDir: dir2 }).list();
  assert.deepEqual(l[0].known_nets, ["192.168.3.0/24"]);
  assert.deepEqual(l[1].known_nets, []);
});

// Dialer scoping, with a fake net that just records what was dialed.
function fakeDialer({ devs, pairing = false, ifaces, extraHosts = [] }) {
  const { createDialer } = require("../src/phone/dialer");
  const dialed = [];
  const enumCalls = [];
  const net = {
    connect: ({ host, port }) => {
      dialed.push(`${host}:${port}`);
      const { EventEmitter } = require("node:events");
      const e = new EventEmitter();
      e.destroy = () => {};
      return e;
    },
  };
  const hostsMod = require("../src/phone/hosts");
  const devices = { list: () => devs, setAddress() {} };
  const dialer = createDialer({
    identity: {},
    devices,
    httpServer: new (require("node:events").EventEmitter)(),
    feed() {},
    isPairing: () => pairing,
    interfaces: () => ifaces,
    enumerate: (allowed) => {
      enumCalls.push(allowed);
      return [...extraHosts, ...hostsMod.subnetHosts(ifaces, allowed)];
    },
    extraHosts,
    net,
    options: { ports: [47800], knownMs: 1e9, netPollMs: 1e9, unreachableSweepMs: 1e9, sweepConnectMs: 5, sweepConcurrency: 1000 },
  });
  return { dialer, dialed, enumCalls };
}

const settle = () => new Promise((r) => setTimeout(r, 120));

test("dialer: outside pairing sweeps only known networks we are on; none = no sweep", async () => {
  const ifaces = { wlan0: [v4("192.168.1.20")], eth0: [v4("10.0.0.5")] };
  const a = fakeDialer({ devs: [{ id: "d", known_nets: ["192.168.1.0/24", "192.168.50.0/24"] }], ifaces });
  a.dialer.start();
  await settle();
  a.dialer.stop();
  assert.ok(a.dialed.length === 253 && a.dialed.every((h) => h.startsWith("192.168.1.")));
  const b = fakeDialer({ devs: [{ id: "d", known_nets: ["192.168.99.0/24"] }], ifaces });
  b.dialer.start();
  await settle();
  b.dialer.stop();
  assert.deepEqual(b.dialed, []);
  const c = fakeDialer({ devs: [{ id: "d", known_nets: ["192.168.99.0/24"] }], ifaces, extraHosts: ["127.0.0.1"] });
  c.dialer.start();
  await settle();
  c.dialer.stop();
  assert.deepEqual(c.dialed, ["127.0.0.1:47800"]); // dev extra hosts always
});

test("dialer: while pairing, every subnet is swept", async () => {
  const ifaces = { wlan0: [v4("192.168.1.20")], eth0: [v4("10.0.0.5")] };
  const a = fakeDialer({ devs: [], pairing: true, ifaces });
  a.dialer.start();
  await settle();
  a.dialer.stop();
  assert.equal(a.enumCalls[0], null);
  assert.ok(a.dialed.some((h) => h.startsWith("10.0.0.")) && a.dialed.some((h) => h.startsWith("192.168.1.")));
});

test("dialer: known loop dials last_ip only when on its network", async () => {
  const ifaces = { wlan0: [v4("192.168.1.20")] };
  const a = fakeDialer({ devs: [{ id: "here", last_ip: "192.168.1.9", last_port: 47801, known_nets: [] }, { id: "away", last_ip: "192.168.7.9", last_port: 47802, known_nets: [] }], ifaces });
  a.dialer.start();
  await settle();
  a.dialer.stop();
  assert.ok(a.dialed.includes("192.168.1.9:47801"));
  assert.ok(!a.dialed.some((h) => h.startsWith("192.168.7.")));
});
