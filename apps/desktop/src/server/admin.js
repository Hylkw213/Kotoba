// What Settings > Server of an always-on server shows and does (issue #166):
// where to reach it, how it is doing, its phones, logs and updates. Signed-in
// browsers and the password are web.js's; backups are backups.js's.
// No `electron` import.
"use strict";

const nodeFs = require("node:fs");
const nodeOs = require("node:os");
const path = require("node:path");

const { isPrivate } = require("../phone/listener");

const VIRTUAL = /^(docker|br-|veth|virbr|podman|cni)/;
const TAIL_BYTES = 256 * 1024;
const LOGS = { api: "api.log", engine: "engine.log" };

// Where the other devices reach this machine: the home network first, then a
// VPN such as Tailscale.
function addresses(interfaces = nodeOs.networkInterfaces()) {
  const out = [];
  for (const [name, list] of Object.entries(interfaces)) {
    if (VIRTUAL.test(name)) continue;
    for (const a of list || []) if (a.family === "IPv4" && !a.internal && isPrivate(a.address)) out.push(a.address);
  }
  const vpn = (ip) => (/^192\.168\./.test(ip) ? 0 : /^(10|172)\./.test(ip) ? 1 : 2);
  return out.sort((a, b) => vpn(a) - vpn(b));
}

// The last lines of a log, which may be big.
async function tail(file, bytes = TAIL_BYTES) {
  const handle = await nodeFs.promises.open(file).catch(() => null);
  if (!handle) return "";
  try {
    const { size } = await handle.stat();
    const from = Math.max(0, size - bytes);
    const { buffer, bytesRead } = await handle.read(Buffer.alloc(size - from), 0, size - from, from);
    const text = buffer.subarray(0, bytesRead).toString("utf8");
    return from ? text.slice(text.indexOf("\n") + 1) : text;
  } finally {
    await handle.close();
  }
}

/**
 * @param {{
 *   phone: any, updates: any, name: string, version: string, dataDir: string, logsDir: string,
 *   eventsFile: string, phonePort: number, webPort: number, publicUrl?: string,
 *   qr?: (text: string) => Promise<string>, interfaces?: () => any,
 * }} options
 */
function createAdmin({ phone, updates, name, version, dataDir, logsDir, eventsFile, phonePort, webPort, publicUrl, qr = (text) => require("qrcode").toDataURL(text, { errorCorrectionLevel: "M", margin: 2, width: 320 }), interfaces }) {
  const startedAt = Date.now();

  async function status({ req }) {
    const all = addresses(interfaces?.());
    // The address this browser used works, so that one is in the QR code.
    const used = String(req.headers.host || "").replace(/:\d+$/, "");
    const best = all.includes(used) ? used : all[0];
    const disk = await nodeFs.promises.statfs(dataDir);
    return {
      name,
      version,
      startedAt,
      web: [...(publicUrl ? [publicUrl] : []), ...all.map((a) => `http://${a}:${webPort}`)],
      phone: best
        ? { addresses: all.map((a) => (phonePort === 47800 ? a : `${a}:${phonePort}`)), qr: await qr(`kotoba-server://${best}:${phonePort}`) }
        : null,
      disk: { total: disk.blocks * disk.bsize, free: disk.bavail * disk.bsize },
      memory: { total: nodeOs.totalmem(), free: nodeOs.freemem() },
      processor: { cores: nodeOs.cpus().length, load: nodeOs.loadavg()[0] },
      phones: phone.listDevices().map(({ id, name: called, connected, lastSeenAt, lastIp }) => ({ id, name: called, connected, lastSeenAt, ip: lastIp })),
    };
  }

  async function activity() {
    const events = [];
    for (const line of (await tail(eventsFile)).split("\n")) {
      try {
        events.push(JSON.parse(line));
      } catch {}
    }
    return events.slice(-200).reverse();
  }

  const updateRoute = (run) => async ({ body }) => {
    try {
      return await run(await body());
    } catch (err) {
      throw Object.assign(err, { status: err.status || 502 }); // GitHub's trouble, in plain words
    }
  };

  return {
    routes: {
      "GET /server/status": status,
      "DELETE /server/phones/*": ({ arg }) => ({ removed: phone.revokeDevice(arg) }),
      "GET /server/activity": activity,
      "GET /server/logs/*": async ({ arg }) => {
        const file = Object.hasOwn(LOGS, arg) ? LOGS[arg] : null;
        if (!file) throw Object.assign(new Error("No such log."), { status: 404 });
        return { text: await tail(path.join(logsDir, file)) };
      },
      "GET /server/updates": () => updates.state(),
      "POST /server/updates/check": updateRoute(() => updates.check()),
      "POST /server/updates/weekly": updateRoute(({ on }) => updates.setWeekly(on)),
      "POST /server/updates/skip": updateRoute(({ version: v }) => updates.skip(v)),
    },
  };
}

module.exports = { createAdmin, addresses, tail };
