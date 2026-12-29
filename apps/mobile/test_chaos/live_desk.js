// The computer's phone service for live_rig.dart: like
// apps/desktop/scripts/phone-dev-server.js, but it only ever dials
// 127.0.0.1 on ports of its own, so it can't meet a real phone or the hub's.
//   node live_desk.js <api port> <data dir> <phone port>
"use strict";
const { PhoneService } = require("../../desktop/src/phone");
const [apiPort, dir, port] = process.argv.slice(2);
const phone = new PhoneService({
  userDataDir: dir, apiSocket: { host: "127.0.0.1", port: Number(apiPort) }, apiToken: undefined, appVersion: "9.9.9", pairingTtlMs: 3600e3,
  extraHosts: ["127.0.0.1"],
  dialer: { interfaces: () => ({ lo: [{ address: "127.0.0.1", netmask: "255.255.255.0", family: "IPv4", mac: "02:00:00:00:00:01", internal: false, cidr: "127.0.0.1/24" }] }), enumerate: () => ["127.0.0.1"], options: { ports: [Number(port)] } },
});
phone.on("status", (e) => console.error(JSON.stringify(e)));
phone.createPairing().then(({ uri }) => console.log(JSON.stringify({ uri })));
setInterval(() => {}, 1 << 30);
process.on("SIGTERM", () => process.exit(0));
