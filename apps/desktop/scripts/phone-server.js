#!/usr/bin/env node
// Proof of concept (issue #166): the phone companion service without the
// desktop app, for an always-on Kotoba server (compose.server.yml,
// scripts/server.sh). Unlike the desktop app it opens a port: phones connect to
// it and sign in with the server's password.
//
//   node scripts/phone-server.js serve     the service (needs KOTOBA_API_PORT, KOTOBA_SERVER_DATA)
//   node scripts/phone-server.js password  set the password (read from stdin)
//   node scripts/phone-server.js address   where phones reach it, and whether it has a password
//   node scripts/phone-server.js phones    list the phones that are signed in
//   node scripts/phone-server.js signout <id>
//   node scripts/phone-server.js health    exit 0 when the service answers
//
// The commands reach the running service over a unix socket in its private
// data folder (0700), so they aren't on the network. Connects and
// disconnects are appended to <data>/phone/events.log, one JSON per line.
"use strict";

const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");

const { PhoneService } = require("../src/phone");
const { privateAddrs } = require("../src/phone/hosts");
const { DEFAULT_PORT } = require("../src/phone/listener");

const dataDir = process.env.KOTOBA_SERVER_DATA || "/data";
const controlSocket = path.join(dataDir, "phone", "control.sock");
const phonePort = Number(process.env.KOTOBA_PHONE_PORT || DEFAULT_PORT);
const eventsFile = path.join(dataDir, "phone", "events.log");

// How often the library folder is looked through for new books. The api does
// that only when it starts, which is often enough for a desktop app.
const SYNC_EVERY_MS = Number(process.env.KOTOBA_SYNC_EVERY_S || 300) * 1000;

// One look; the api answers 4xx while there is no library folder. Never
// rejects: the next one is minutes away.
function syncLibrary({ port, token, request = http.request }) {
  return new Promise((resolve) => {
    const headers = { host: "kotoba", ...(token ? { authorization: `Bearer ${token}` } : {}) };
    const req = request({ host: "127.0.0.1", port, method: "POST", path: "/api/library/sync", headers }, (res) => {
      res.on("error", () => resolve(null));
      res.on("end", () => resolve(res.statusCode));
      res.resume();
    });
    req.setTimeout(10 * 60 * 1000, () => req.destroy());
    req.on("error", () => resolve(null));
    req.on("close", () => resolve(null));
    req.end();
  });
}

// Whether something under `dir` changed in the last `quietMs`: a book that is
// still being copied there would be added half, and stay failed.
async function stillChanging(dir, quietMs = 60000, now = Date.now()) {
  for (const entry of await fs.promises.readdir(dir, { withFileTypes: true, recursive: true }).catch(() => [])) {
    if (!entry.isFile()) continue;
    const stat = await fs.promises.stat(path.join(entry.parentPath, entry.name)).catch(() => null);
    if (stat && now - stat.ctimeMs < quietMs) return true;
  }
  return false;
}

// --- the service ------------------------------------------------------------

function createControl(phone) {
  const routes = {
    "GET /phones": () => phone.listDevices(),
    "GET /password": () => ({ set: phone.password.isSet() }),
    "POST /password": async (req) => {
      let data = "";
      for await (const part of req) data += part;
      await phone.password.set(data);
      return {};
    },
  };
  return http.createServer(async (req, res) => {
    let status = 200;
    let body;
    try {
      const signout = /^\/phones\/([a-f0-9]+)$/.exec(req.url);
      const route = routes[`${req.method} ${req.url}`];
      if (route) body = await route(req);
      else if (signout && req.method === "DELETE") body = { removed: phone.revokeDevice(signout[1]) };
      else [status, body] = [404, { error: "not found" }];
    } catch (err) {
      [status, body] = [500, { error: err.message }];
    }
    res.writeHead(status, { "content-type": "application/json" });
    res.end(JSON.stringify(body));
  });
}

async function serve() {
  const port = Number(process.env.KOTOBA_API_PORT || 8000);
  const phone = new PhoneService({
    userDataDir: dataDir,
    apiSocket: { host: "127.0.0.1", port },
    apiToken: process.env.KOTOBA_API_TOKEN,
    desktopName: process.env.KOTOBA_SERVER_NAME || os.hostname(),
    appVersion: require("../package.json").version,
    listen: { port: phonePort },
    samplesDirs: [path.join(__dirname, "..", "..", "web", "public", "voice-samples")],
  });
  const log = (evt) => {
    const line = JSON.stringify({ at: new Date().toISOString(), ...evt });
    console.log(line);
    if (evt.type === "inbox") return;
    try {
      fs.appendFileSync(eventsFile, `${line}\n`, { mode: 0o600 });
    } catch (err) {
      console.error(`can't write ${eventsFile}: ${err.message}`);
    }
  };
  phone.on("status", log);
  await phone.start(); // also makes the 0700 folder the control socket goes in
  log({ type: "started" });

  fs.rmSync(controlSocket, { force: true }); // left behind by a crash
  const control = createControl(phone);
  // The listening control socket also keeps node running: the phone
  // service's own timers are unref'd.
  await new Promise((resolve, reject) => control.once("error", reject).listen(controlSocket, resolve));

  let syncing = false;
  const syncTimer = setInterval(async () => {
    if (syncing) return;
    syncing = true;
    if (!(await stillChanging("/home/kotoba"))) await syncLibrary({ port, token: process.env.KOTOBA_API_TOKEN });
    syncing = false;
  }, SYNC_EVERY_MS);

  let stopping = false;
  const stop = async () => {
    if (stopping) return;
    stopping = true;
    clearInterval(syncTimer);
    control.close();
    await phone.stop().catch(() => {});
    log({ type: "stopped" });
    process.exit(0);
  };
  for (const sig of ["SIGINT", "SIGTERM"]) process.on(sig, stop);
}

// --- the commands -----------------------------------------------------------

function call(method, url, body) {
  return new Promise((resolve, reject) => {
    const req = http.request({ socketPath: controlSocket, method, path: url }, (res) => {
      let data = "";
      res.on("data", (c) => (data += c));
      res.on("error", reject);
      res.on("end", () => {
        const answer = JSON.parse(data);
        if (res.statusCode === 200) resolve(answer);
        else reject(new Error(answer.error));
      });
    });
    req.setTimeout(10000, () => req.destroy(new Error("the phone service doesn't answer")));
    req.on("error", reject);
    req.end(body);
  });
}

async function password() {
  await call("POST", "/password", fs.readFileSync(0, "utf8").replace(/\r?\n$/, ""));
  console.log("The password is set. Phones that are signed in stay signed in.");
}

async function address() {
  const { set } = await call("GET", "/password");
  for (const a of privateAddrs()) console.log(`${a.address}:${phonePort}`);
  if (!set) process.exitCode = 3; // server.sh asks for one
}

async function phones() {
  const list = await call("GET", "/phones");
  if (!list.length) console.log("No phones signed in yet.");
  for (const d of list) {
    const seen = d.lastSeenAt ? new Date(d.lastSeenAt).toISOString() : "never";
    console.log(`${d.id}  ${d.name}  ${d.connected ? "connected" : "not connected"}  last seen ${seen}  ${d.lastIp ?? ""}`);
  }
}

async function signout(id) {
  if (!/^[a-f0-9]+$/.test(id || "")) throw new Error("usage: signout <id> (the id is in the list of phones)");
  const { removed } = await call("DELETE", `/phones/${id}`);
  if (!removed) throw new Error(`no phone with id ${id}`);
  console.log("Signed out.");
}

const commands = { serve, password, address, phones, signout, health: () => call("GET", "/phones") };

if (require.main === module) {
  const [name, arg] = process.argv.slice(2);
  if (!Object.hasOwn(commands, name ?? "")) {
    console.error(`usage: phone-server.js ${Object.keys(commands).join("|")}`);
    process.exit(2);
  }
  commands[name](arg).catch((err) => {
    console.error(`FAIL: ${err.message}`);
    process.exit(1);
  });
}

module.exports = { createControl, stillChanging, syncLibrary };
