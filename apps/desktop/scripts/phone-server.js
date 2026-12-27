#!/usr/bin/env node
// Proof of concept (issue #166): what an always-on Kotoba server has instead
// of the desktop app (compose.server.yml, scripts/server.sh): the phone
// companion service, the web interface with its login (src/server/web.js) and
// the nightly backups (src/server/backups.js). Unlike the desktop app it opens
// ports: one for phones, one for browsers, with the same password.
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

const { version } = require("../package.json");
const { PhoneService } = require("../src/phone");
const { createDevices } = require("../src/phone/devices");
const { ensureDir, writePrivate } = require("../src/phone/identity");
const { DEFAULT_PORT } = require("../src/phone/listener");
const { requestOverSocket } = require("../src/scheme");
const { addresses, createAdmin } = require("../src/server/admin");
const { createBackups, isTimeZone } = require("../src/server/backups");
const { DEFAULT_WEB_PORT, createWeb } = require("../src/server/web");
const { createUpdates } = require("../src/updates");

const dataDir = process.env.KOTOBA_SERVER_DATA || "/data";
const controlSocket = path.join(dataDir, "phone", "control.sock");
const phonePort = Number(process.env.KOTOBA_PHONE_PORT || DEFAULT_PORT);
const webPort = Number(process.env.KOTOBA_WEB_PORT || DEFAULT_WEB_PORT);
const eventsFile = path.join(dataDir, "phone", "events.log");
const EVENTS_MAX = 2 * 1024 * 1024;

// The server's home folder, as the api sees it too.
const homeDir = "/home/kotoba";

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

// <dir>/settings.json: { backups, updates, timeZone, folderSet }.
function createSettings(dir) {
  const file = path.join(dir, "settings.json");
  const read = () => {
    try {
      return JSON.parse(fs.readFileSync(file, "utf8"));
    } catch {
      return {};
    }
  };
  return {
    read,
    write(patch) {
      ensureDir(fs, dir);
      writePrivate(fs, file, JSON.stringify({ ...read(), ...patch }, null, 2));
    },
  };
}

// A new server's library folder: books put in it show up by themselves. Once,
// so that another choice in Settings stays. Resolves to whether it's done.
async function setLibraryFolder({ settings, call, folder }) {
  if (settings.read().folderSet) return true;
  const now = await call("GET", "/api/settings").catch(() => null);
  if (now?.status !== 200) return false; // still starting
  if (!now.body.library_folder_path) {
    await fs.promises.mkdir(folder, { recursive: true });
    const { status } = await call("PUT", "/api/settings", { library_folder_path: folder });
    if (status >= 300) return false;
  }
  settings.write({ folderSet: true });
  return true;
}

function createControl(phone, web = { setupCode: () => null }) {
  const routes = {
    "GET /phones": () => phone.listDevices(),
    "GET /password": () => ({ set: phone.password.isSet(), code: web.setupCode() }),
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
  const apiSocket = { host: "127.0.0.1", port };
  const token = process.env.KOTOBA_API_TOKEN;
  const name = process.env.KOTOBA_SERVER_NAME || os.hostname();
  const phone = new PhoneService({
    userDataDir: dataDir,
    apiSocket,
    apiToken: token,
    desktopName: name,
    appVersion: version,
    listen: { port: phonePort },
    samplesDirs: [path.join(__dirname, "..", "..", "web", "public", "voice-samples")],
  });
  const log = (evt) => {
    if (evt.type === "setup_code") {
      // Only here: who can read this log is the server's owner.
      console.log(`\n  To set Kotoba up, open ${webAddress()} and enter this code: ${evt.code}\n`);
      return;
    }
    const line = JSON.stringify({ at: new Date().toISOString(), ...evt });
    console.log(line);
    if (evt.type === "inbox") return;
    try {
      if (fs.statSync(eventsFile, { throwIfNoEntry: false })?.size > EVENTS_MAX) fs.renameSync(eventsFile, `${eventsFile}.1`);
      fs.appendFileSync(eventsFile, `${line}\n`, { mode: 0o600 });
    } catch (err) {
      console.error(`can't write ${eventsFile}: ${err.message}`);
    }
  };
  phone.on("status", log);
  await phone.start(); // also makes the 0700 folder the control socket goes in
  log({ type: "started" });

  fs.rmSync(controlSocket, { force: true }); // left behind by a crash

  const webDir = path.join(dataDir, "web");
  const settings = createSettings(webDir);
  const call = (method, route, json) => requestOverSocket(apiSocket, { method, path: route, token, json, timeoutMs: 120000 });
  const updates = createUpdates({
    fetch,
    readSettings: settings.read,
    writeSettings: settings.write,
    currentVersion: version,
    onFound: (found) => log({ type: "update_found", version: found.version }),
  });
  const backups = createBackups({ dir: "/backups", call, readSettings: settings.read, writeSettings: settings.write, emit: log });
  const publicUrl = process.env.KOTOBA_PUBLIC_URL || "";
  const admin = createAdmin({ phone, updates, name, version, dataDir, logsDir: "/logs", eventsFile, phonePort, webPort, publicUrl });
  const web = createWeb({
    password: phone.password,
    sessions: createDevices({ phoneDir: webDir }),
    distDir: path.join(__dirname, "..", "..", "web", "dist"),
    apiSocket,
    apiToken: token,
    name,
    publicUrl,
    trustedProxies: (process.env.KOTOBA_TRUSTED_PROXY || "").split(",").map((ip) => ip.trim()).filter(Boolean),
    routes: { ...admin.routes, ...backups.routes },
    emit: log,
    // The nightly backups' hour is in the time zone of the first browser.
    onSignIn: (body) => {
      if (!settings.read().timeZone && isTimeZone(body.timeZone)) settings.write({ timeZone: body.timeZone });
    },
  });
  // Phones go on working when the port is taken.
  await web.start({ port: webPort }).catch((err) => log({ type: "error", code: "web_port", message: `The web interface can't start: ${err.message}` }));
  backups.start();
  updates.start();

  const control = createControl(phone, web);
  // The listening control socket also keeps node running: the phone
  // service's own timers are unref'd.
  await new Promise((resolve, reject) => control.once("error", reject).listen(controlSocket, resolve));

  const folderTimer = setInterval(async () => {
    if (await setLibraryFolder({ settings, call, folder: path.join(homeDir, "Books") }).catch(() => false)) clearInterval(folderTimer);
  }, 3000);

  let syncing = false;
  const syncTimer = setInterval(async () => {
    if (syncing) return;
    syncing = true;
    if (!(await stillChanging(homeDir))) await syncLibrary({ port, token });
    syncing = false;
  }, SYNC_EVERY_MS);

  let stopping = false;
  const stop = async () => {
    if (stopping) return;
    stopping = true;
    clearInterval(syncTimer);
    clearInterval(folderTimer);
    backups.stop();
    updates.stop();
    web.stop();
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

const webAddress = () => process.env.KOTOBA_PUBLIC_URL || `http://${addresses()[0] || "localhost"}:${webPort}`;

async function address() {
  const { set, code } = await call("GET", "/password");
  console.log("In a browser:");
  for (const a of addresses()) console.log(`    http://${a}:${webPort}`);
  if (!set) console.log(`    To set it up, enter this code: ${code}`);
  console.log("In the phone app ('Connect to a computer or server'), if it doesn't find the server itself:");
  for (const a of addresses()) console.log(`    ${a}${phonePort === DEFAULT_PORT ? "" : `:${phonePort}`}`);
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

module.exports = { createControl, createSettings, setLibraryFolder, stillChanging, syncLibrary };
