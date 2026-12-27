// The backups of an always-on server (issue #166): the ones it makes every
// night, and the files in its backups folder, which the web interface can
// download, add and restore. The api makes and reads them; it sees the same
// folder at the same path. No `electron` import.
"use strict";

const nodeFs = require("node:fs");
const path = require("node:path");
const { pipeline } = require("node:stream/promises");

const { autoBackup, cleanSettings } = require("../backup");

const NAME = /^[A-Za-z0-9][A-Za-z0-9 ._()-]{0,150}\.zip$/i;
const NIGHTLY = /^kotoba-nightly-\d{4}-\d{2}-\d{2}-\d{6}\.zip$/;
const DEFAULTS = { on: true, hour: 3, keep: 7 };
const TICK_MS = 60 * 1000;
const RETRY_MS = 3600 * 1000;

const fail = (status, message) => Object.assign(new Error(message), { status });

// { day: "2026-12-27", hour: 3, stamp: "2026-12-27-030001" } in `timeZone`:
// a container's own clock is on UTC.
function clock(ms, timeZone) {
  const parts = {};
  const format = new Intl.DateTimeFormat("en-CA", { timeZone, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" });
  for (const { type, value } of format.formatToParts(ms)) parts[type] = value;
  const day = `${parts.year}-${parts.month}-${parts.day}`;
  return { day, hour: Number(parts.hour), stamp: `${day}-${parts.hour}${parts.minute}${parts.second}` };
}

function isTimeZone(name) {
  try {
    return typeof name === "string" && !!new Intl.DateTimeFormat("en", { timeZone: name });
  } catch {
    return false;
  }
}

/**
 * @param {{
 *   dir: string, call: (method: string, path: string, json?: any) => Promise<{ status: number, body: any }>,
 *   readSettings: () => any, writeSettings: (patch: any) => void,
 *   emit?: (event: Record<string, any>) => void, now?: () => number, pollMs?: number,
 * }} options  readSettings: { backups, timeZone, ... }, shared with others
 */
function createBackups({ dir, call, readSettings, writeSettings, emit = () => {}, now = Date.now, pollMs }) {
  const fs = nodeFs.promises;
  let timer = null;
  let busy = false;

  const saved = () => ({ ...DEFAULTS, ...readSettings().backups });
  const save = (patch) => writeSettings({ backups: { ...saved(), ...patch } });
  const zone = () => (isTimeZone(readSettings().timeZone) ? readSettings().timeZone : "UTC");

  async function api(method, route, json) {
    const { status, body } = await call(method, `/api/backup/${route}`, json);
    if (status < 300) return body;
    throw fail(status === 409 || status === 400 ? status : 502, typeof body?.detail === "string" ? body.detail : `Kotoba answered with an error (${status}).`);
  }

  async function list() {
    const files = [];
    for (const name of await fs.readdir(dir).catch(() => [])) {
      if (!NAME.test(name)) continue;
      const stat = await fs.stat(path.join(dir, name)).catch(() => null);
      if (stat?.isFile()) files.push({ name, bytes: stat.size, at: stat.mtimeMs, nightly: NIGHTLY.test(name) });
    }
    return files.sort((a, b) => b.at - a.at);
  }

  async function fileOf(name) {
    const file = path.join(dir, String(name));
    if (!NAME.test(String(name)) || !(await fs.stat(file).catch(() => null))?.isFile()) throw fail(404, "That backup isn't there any more.");
    return file;
  }

  // Only its own: a backup made by hand, or added, stays until it is deleted.
  async function prune() {
    const nightly = (await list()).filter((f) => f.nightly).sort((a, b) => (a.name < b.name ? 1 : -1));
    for (const f of nightly.slice(saved().keep)) await fs.rm(path.join(dir, f.name), { force: true });
  }

  // Looked at every minute, so that a server that was off at that hour makes
  // its backup once it is on.
  async function tick() {
    const s = saved();
    const at = clock(now(), zone());
    if (busy || !s.on || at.hour < s.hour || s.lastDay === at.day || now() < (s.retryAt || 0)) return;
    busy = true;
    try {
      const status = await api("GET", "status").catch(() => null);
      // Kotoba is still starting, or something else runs: the next minute.
      if (!status || status.state === "running" || status.state === "ready") return;
      if ((await api("GET", "estimate")).books === 0) return; // a new server
      await autoBackup({
        dir,
        name: `kotoba-nightly-${at.stamp}.zip`,
        request: (route, json) => call("POST", route, json),
        get: (route) => call("GET", route),
        ...(pollMs === undefined ? {} : { pollMs }),
      });
      save({ lastDay: at.day, lastAt: now(), error: null, retryAt: null });
      emit({ type: "backup_made", nightly: true });
      await prune();
    } catch (err) {
      save({ error: err.message, retryAt: now() + RETRY_MS });
      emit({ type: "backup_failed", message: err.message });
    } finally {
      busy = false;
    }
  }

  async function add(req, wanted) {
    const base = String(wanted || "").replace(/\.zip$/i, "").replace(/[^A-Za-z0-9 ._()-]/g, "_").replace(/^[^A-Za-z0-9]+/, "").slice(0, 100) || "backup";
    let name = `${base}.zip`;
    // Never named like a nightly one, which would get it cleaned up.
    for (let n = 2; NIGHTLY.test(name) || nodeFs.existsSync(path.join(dir, name)); n++) name = `${base} (${n}).zip`;
    const part = path.join(dir, `.adding-${process.pid}-${now()}.zip`);
    try {
      await fs.mkdir(dir, { recursive: true });
      await pipeline(req, nodeFs.createWriteStream(part));
      await api("POST", "inspect", { path: part }); // a backup at all?
      await fs.rename(part, path.join(dir, name));
    } catch (err) {
      await fs.rm(part, { force: true });
      if (err.code === "ENOSPC") throw fail(507, "The server's disk is full.");
      throw err;
    }
    return { name };
  }

  async function download(name, res) {
    const file = await fileOf(name);
    const { size } = await fs.stat(file);
    res.writeHead(200, { "content-type": "application/zip", "content-length": size, "content-disposition": `attachment; filename="${name}"`, "cache-control": "no-store" });
    await pipeline(nodeFs.createReadStream(file), res).catch(() => {}); // cancelled in the browser
  }

  const overview = async () => {
    const { on, hour, keep, lastAt = null, error = null } = saved();
    return { on, hour, keep, lastAt, error, timeZone: zone(), files: await list() };
  };

  const routes = {
    "GET /server/backups": overview,
    "PUT /server/backups": async ({ body }) => {
      const given = await body();
      const patch = {};
      const whole = (v, min, max) => Number.isInteger(v) && v >= min && v <= max;
      if (typeof given.on === "boolean") patch.on = given.on;
      if (whole(given.hour, 0, 23)) patch.hour = given.hour;
      if (whole(given.keep, 1, 365)) patch.keep = given.keep;
      if (isTimeZone(given.timeZone)) writeSettings({ timeZone: given.timeZone });
      save({ ...patch, retryAt: null });
      return overview();
    },
    "POST /server/backups": async ({ body }) => {
      const given = await body();
      await fs.mkdir(dir, { recursive: true });
      await api("POST", "create", {
        path: path.join(dir, `kotoba-backup-${clock(now(), zone()).stamp}.zip`),
        include_audio: given.audio === true,
        include_library: given.library === true,
        window_settings: cleanSettings(given.windowSettings),
      });
      emit({ type: "backup_started" });
      return {};
    },
    "POST /server/backups/add": ({ req }) => add(req, new URL(req.url, "http://kotoba").searchParams.get("name")),
    "GET /server/backups/*": ({ arg, res }) => download(arg, res),
    "DELETE /server/backups/*": async ({ arg }) => {
      await fs.rm(await fileOf(arg));
      return {};
    },
    "GET /server/backup-contents/*": async ({ arg }) => ({ name: arg, ...(await api("POST", "inspect", { path: await fileOf(arg) })) }),
    "POST /server/restore/*": async ({ arg }) => {
      const file = await fileOf(arg);
      const { library_folder } = await api("POST", "inspect", { path: file });
      await api("POST", "restore", { path: file, library_folder });
      emit({ type: "restore_started", name: arg });
      return {};
    },
    // The restored library is put in place when the api starts, and Docker
    // starts it again when it stops.
    "POST /server/restart": async () => {
      if ((await api("GET", "status")).state !== "ready") throw fail(409, "There is no restored library waiting.");
      const { status } = await call("POST", "/api/shutdown");
      if (status >= 300) throw fail(502, `Kotoba couldn't restart (${status}).`);
      return {};
    },
  };

  return {
    routes,
    tick,
    start() {
      for (const name of nodeFs.existsSync(dir) ? nodeFs.readdirSync(dir) : []) {
        if (name.startsWith(".adding-")) nodeFs.rmSync(path.join(dir, name), { force: true }); // cut off by a restart
      }
      timer = setInterval(tick, TICK_MS);
      timer.unref();
    },
    stop: () => clearInterval(timer),
  };
}

module.exports = { createBackups, clock, isTimeZone };
