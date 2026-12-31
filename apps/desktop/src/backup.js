// Settings -> "Backup": the file dialogs, and the api calls that take the
// chosen path (apps/api/app/routers/backup.py). The window only says what to
// include; it never sends a path to a backup (src/scheme.js refuses those
// routes), and it follows the progress through GET /api/backup/status.
//
// No electron import; `dialog` and `request` are injected.
"use strict";

const path = require("node:path");

const FILTERS = [{ name: "Kotoba backup", extensions: ["zip"] }];

// Inspecting reads a file that may be on a slow disk; the jobs themselves
// answer at once.
const TIMEOUT_MS = 120000;

function localDate(d) {
  const two = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())}`;
}

// Only short strings, and not too many: this ends up in the backup file.
function cleanSettings(value) {
  const out = {};
  if (!value || typeof value !== "object") return out;
  for (const [k, v] of Object.entries(value).slice(0, 50)) {
    if (typeof v === "string" && k.length <= 100 && v.length <= 100000) out[k] = v;
  }
  return out;
}

// request(path, json) -> { status, body }
function createBackup({ dialog, request, documentsDir, now = () => new Date() }) {
  let chosen = null; // the backup the window was last shown the contents of

  async function post(route, json) {
    const { status, body } = await request(`/api/backup/${route}`, json, TIMEOUT_MS);
    if (status < 300) return body;
    throw new Error((body && typeof body.detail === "string" && body.detail) || `Kotoba answered with an error (${status}).`);
  }

  return {
    // -> false if cancelled in the dialog, true once the backup is running.
    async create(win, options) {
      const { audio, library, windowSettings } = options && typeof options === "object" ? options : {};
      const result = await dialog.showSaveDialog(win, {
        title: "Back up Kotoba",
        defaultPath: path.join(documentsDir(), `kotoba-backup-${localDate(now())}.zip`),
        filters: FILTERS,
        properties: ["createDirectory", "showOverwriteConfirmation"],
      });
      if (result.canceled || !result.filePath) return false;
      const target = result.filePath.toLowerCase().endsWith(".zip") ? result.filePath : `${result.filePath}.zip`;
      if (target !== result.filePath && (await this.exists(target))) {
        // The dialog asked about the name without ".zip".
        throw new Error(`${path.basename(target)} already exists. Choose another name.`);
      }
      await post("create", {
        path: target,
        include_audio: audio === true,
        include_library: library === true,
        window_settings: cleanSettings(windowSettings),
      });
      return true;
    },
    exists: (file) =>
      require("node:fs").promises.access(file).then(
        () => true,
        () => false,
      ),
    // -> null if cancelled, else the file's name and what is in it.
    async choose(win) {
      const result = await dialog.showOpenDialog(win, {
        title: "Choose a Kotoba backup",
        defaultPath: documentsDir(),
        filters: FILTERS,
        properties: ["openFile"],
      });
      if (result.canceled || !result.filePaths[0]) return null;
      const file = result.filePaths[0];
      chosen = null;
      const contents = await post("inspect", { path: file });
      chosen = file;
      return { name: path.basename(file), ...contents };
    },
    // Restores the file choose() returned last.
    async restore(libraryFolder) {
      if (!chosen) throw new Error("Choose a backup first.");
      await post("restore", { path: chosen, library_folder: typeof libraryFolder === "string" && libraryFolder ? libraryFolder : null });
      return true;
    },
  };
}

// So many questions in a row without an answer (each waits 5 s) and the api
// is taken to be gone.
const MAX_MISSED = 12;

// A backup made without asking where (#320: before installing another
// version): the library without its audio, into `dir`, waiting until it is
// done. Resolves to the file's path; a failure throws with the api's reason.
// Aborting `signal` stops it. request(path, json) POSTs; get(path) GETs; both -> { status, body }.
async function autoBackup({ request, get, dir, name, signal = /** @type {AbortSignal | null} */ (null), pollMs = 500, sleep = (ms) => new Promise((r) => setTimeout(r, ms)), fs = require("node:fs").promises }) {
  await fs.mkdir(dir, { recursive: true });
  const file = path.join(dir, name);
  const started = await request("/api/backup/create", { path: file, include_audio: false, include_library: false, window_settings: {} });
  if (started.status >= 300) {
    const detail = started.body && typeof started.body.detail === "string" ? started.body.detail : null;
    throw new Error(detail || `The backup couldn't start (${started.status}).`);
  }
  for (let missed = 0; ; ) {
    await sleep(pollMs);
    if (signal && signal.aborted) {
      await request("/api/backup/cancel", {}).catch(() => {});
      await fs.rm(file, { force: true });
      throw signal.reason;
    }
    // No answer in time isn't a failed backup: the api can be busy with a book.
    // Giving up here would leave the backup running, in the way of the next.
    const { status, body } = await get("/api/backup/status").catch((err) => {
      if (++missed >= MAX_MISSED) throw err;
      return { status: 0, body: null };
    });
    if (status === 0) continue;
    missed = 0;
    if (status >= 300 || !body) throw new Error(`Couldn't follow the backup (${status}).`);
    if (body.state === "done") return file;
    if (body.state === "failed" || body.state === "cancelled") throw new Error(body.error || "The backup didn't finish.");
  }
}


// The backups made before an install: "kotoba-before-<version>-from-<this
// version>-<date>-<time>.zip" (1.0.0 left out "-from-..."). One made before a
// forced downgrade is named "kotoba-forced-...", so it is never cleaned up.
const AUTO_NAME = /^kotoba-before-\d+\.\d+\.\d+(?:-dev\.\d+)?(?:-from-(\d+\.\d+\.\d+(?:-dev\.\d+)?))?-(\d{4}-\d{2}-\d{2}-\d{4}(?:\d{2})?)\.zip$/;
const KEEP_AUTO = 5;

function autoBackupName({ version, current, forced = false, date = new Date() }) {
  const two = (n) => String(n).padStart(2, "0");
  return `kotoba-${forced ? "forced" : "before"}-${version}-from-${current}-${localDate(date)}-${two(date.getHours())}${two(date.getMinutes())}${two(date.getSeconds())}.zip`;
}

// Deletes all but the newest KEEP_AUTO of those, and also keeps the newest
// one made on a release: after a run of nightly test builds that is the one
// to go back to that release with. Any other file is left alone, and so is
// `keep`. Never throws: the update went fine.
async function pruneAutoBackups({ dir, keep = [], fs = require("node:fs").promises, log = /** @type {(m: string) => void} */ (() => {}) }) {
  try {
    const found = [];
    for (const name of await fs.readdir(dir)) {
      const m = AUTO_NAME.exec(name);
      if (m) found.push({ name, onRelease: !(m[1] || "").includes("-dev."), at: m[2] });
    }
    found.sort((a, b) => (a.at < b.at ? 1 : a.at > b.at ? -1 : 0));
    const lastRelease = found.find((f) => f.onRelease);
    for (const f of found.slice(KEEP_AUTO)) {
      const file = path.join(dir, f.name);
      if (f === lastRelease || keep.includes(file)) continue;
      await fs.rm(file, { force: true });
      log(`removed the old automatic backup ${f.name}`);
    }
  } catch (err) {
    log(`cleaning up old backups failed: ${err && err.message}`);
  }
}

module.exports = { createBackup, cleanSettings, autoBackup, autoBackupName, pruneAutoBackups };
