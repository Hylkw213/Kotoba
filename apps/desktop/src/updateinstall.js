// Installing a new version from GitHub, inside the app (ADR 0047, which
// amends ADR 0039). Only ever started by the user's click in Settings >
// Updates: nothing here runs by itself, and the weekly check still only says
// that there is a new version.
//
// The release's `release.json` (written by the release job, #318) lists its
// files with their size and SHA-256. The file for this kind of install is
// downloaded by the main process (same anonymous request as the check: no
// cookies, User-Agent "Kotoba"), checked against that list, and only then
// put in place:
//
// - AppImage: downloaded next to the running AppImage (same filesystem),
//   made executable and renamed over it in one step. The running copy keeps
//   working (it is mounted from the old file); the next start is the new one.
//   A folder Kotoba can't write to means the release link instead.
// - Windows (NSIS, per user): the installer is downloaded to the temp folder
//   and run silently (/S) into the folder Kotoba is installed in, once Kotoba
//   has stopped its processes; "Restart" adds --force-run, which starts the
//   new version when the installer is done.
// - deb, pacman, tar.gz, AUR: no self-update; the package manager (or the
//   user) owns the files.
//
// No electron import: fetch, fs, spawn and the paths are injected.
"use strict";

const crypto = require("node:crypto");
const nodeFs = require("node:fs");
const path = require("node:path");
const { REPO, HEADERS, OFFLINE, BUSY, AGAIN_MS, isTestVersion, releaseTag } = require("./github");

const MANIFEST_TIMEOUT_MS = 15 * 1000;
// A connection that receives nothing for this long has stalled.
const STALL_MS = 30 * 1000;
// A download that breaks off goes on where it was, after these waits; when
// none of them brought anything more, it failed.
const RETRY_MS = [1000, 3000, 10 * 1000, 25 * 1000];
// At most this often a progress message goes to the window.
const PROGRESS_MS = 250;

// The kinds a release.json lists (#318), and the ones that install themselves.
const KINDS = ["appimage", "nsis", "deb", "pacman", "tar.gz"];
const SELF_INSTALL = ["appimage", "nsis"];

const NO_MANIFEST = "This release has no list of its files, so Kotoba can't install it. Download it from GitHub instead.";
const NO_FILE = "This release has no package for this kind of install. Download it from GitHub instead.";
const MISMATCH = "The download didn't match what the release lists, so it was deleted. Try again.";
const STALLED = "The download stopped. Check your internet connection and try again.";
const MOVED = "Kotoba's AppImage isn't where it was when you opened it, so it can't be replaced. If you moved or renamed it, close Kotoba, open it from its new place and try again.";
const DISK_FULL = "There isn't enough free disk space for the new version. Free some space and try again.";
const TEST_GONE = "This test build is no longer on GitHub: newer ones replaced it. Check for updates again.";

function failure(message, code) {
  const err = /** @type {Error & { code?: string }} */ (new Error(message));
  err.code = code;
  return err;
}

// Whether this program is the one in $APPIMAGE. Everything started from
// another AppImage (a terminal or an editor, for one) inherits its variables,
// and an installed Kotoba would then replace that other app with itself. The
// AppImage's own start puts its mount in $APPDIR, and Kotoba runs from there.
function insideAppImage({ env, execPath, fs }) {
  if (!env.APPDIR) return false;
  const real = (p) => {
    try {
      return fs.realpathSync(p);
    } catch {
      return path.resolve(p);
    }
  };
  return real(execPath).startsWith(real(env.APPDIR) + path.sep);
}

// How this copy was installed: "appimage", "nsis", "aur", "deb", "pacman",
// "tar.gz", or null when it isn't a packaged app (dev mode). Only AppImage
// and NSIS installs update themselves; the others keep the release link.
function installKind({
  platform = process.platform,
  env = process.env,
  isPackaged = true,
  resourcesPath = "",
  execPath = process.execPath,
  fs = nodeFs,
} = {}) {
  if (!isPackaged) return null;
  if (platform === "win32") {
    // electron-builder's NSIS installer puts its uninstaller next to the exe;
    // without it this is an unpacked folder, not an installed copy.
    return fs.existsSync(path.join(path.dirname(execPath), "Uninstall Kotoba.exe")) ? "nsis" : "tar.gz";
  }
  if (platform !== "linux") return null;
  if (env.APPIMAGE && insideAppImage({ env, execPath, fs })) return "appimage";
  try {
    // packaging/aur/PKGBUILD writes this marker.
    if (fs.readFileSync(path.join(resourcesPath, "package-type"), "utf8").trim() === "aur") return "aur";
  } catch {
    // no marker
  }
  // package.json's name is the deb and pacman package name.
  if (fs.existsSync("/var/lib/dpkg/info/kotoba-audiobooks.list")) return "deb";
  try {
    if (fs.readdirSync("/var/lib/pacman/local").some((d) => d.startsWith("kotoba-audiobooks-"))) return "pacman";
  } catch {
    // not pacman
  }
  return "tar.gz";
}

const canSelfInstall = (kind) => SELF_INSTALL.includes(kind);

// A release.json for `version`, or null when it isn't a usable one. Only
// plain file names: they become part of a URL and a path.
function parseManifest(json, version) {
  if (!json || typeof json !== "object" || json.version !== version || !Array.isArray(json.files)) return null;
  const files = [];
  for (const f of json.files) {
    if (!f || typeof f !== "object") return null;
    if (typeof f.name !== "string" || !/^[A-Za-z0-9][A-Za-z0-9._+-]*$/.test(f.name)) return null;
    if (!KINDS.includes(f.kind)) continue; // a kind this version doesn't know
    if (!Number.isSafeInteger(f.size) || f.size <= 0) return null;
    if (typeof f.sha256 !== "string" || !/^[0-9a-f]{64}$/i.test(f.sha256)) return null;
    files.push({ name: f.name, kind: f.kind, size: f.size, sha256: f.sha256.toLowerCase() });
  }
  return { version, schema: Number.isSafeInteger(json.schema) ? json.schema : null, files };
}

const downloadBase = (version) => `https://github.com/${REPO}/releases/download/${releaseTag(version)}`;

/**
 * @param {object} deps
 * @param {(url: string, opts: any) => Promise<any>} deps.fetch
 * @param {string | null} deps.kind  installKind()
 * @param {string} [deps.appImagePath]  $APPIMAGE
 * @param {string} deps.tempDir  for the Windows installer
 * @param {string} [deps.execPath]  the Windows install folder is its folder
 * @param {(cmd: string, args: string[], opts: any) => any} [deps.spawn]
 * @param {(state: any) => void} [deps.onChange]
 * @param {(message: string) => void} [deps.log]
 * @param {any} [deps.fs]  node:fs/promises
 * @param {() => number} [deps.now]
 * @param {(fn: () => void, ms: number) => any} [deps.setTimer]
 * @param {(timer: any) => void} [deps.clearTimer]
 */
function createInstaller({
  fetch,
  kind,
  appImagePath = "",
  tempDir,
  execPath = process.execPath,
  spawn = require("node:child_process").spawn,
  fs = nodeFs.promises,
  onChange = () => {},
  log = () => {},
  now = Date.now,
  setTimer = setTimeout,
  clearTimer = clearTimeout,
}) {
  /** @type {{ phase: string, version: string | null, received: number, total: number, error: string | null, code: string | null }} */
  let st = { phase: "idle", version: null, received: 0, total: 0, error: null, code: null };
  let ready = null; // { version, file } once a verified download is in place
  let launched = false;
  let abort = null;
  let lastProgress = 0;

  const state = () => ({ ...st, kind, self: canSelfInstall(kind) });
  function set(patch) {
    st = { ...st, ...patch };
    onChange(state());
  }

  // Nothing going on. A version that was made ready before the one that was
  // cancelled still is, and still starts next time.
  const resting = () => ({ phase: ready && !launched ? "ready" : "idle", version: ready && !launched ? ready.version : null, error: null, code: null });

  async function getManifest(version, signal) {
    const ask = () =>
      fetch(`${downloadBase(version)}/release.json`, {
        headers: { ...HEADERS, Accept: "application/json" },
        credentials: "omit",
        cache: "no-store",
        signal: AbortSignal.any([signal, AbortSignal.timeout(MANIFEST_TIMEOUT_MS)]),
      });
    let res;
    try {
      res = await ask();
      if (res.status >= 500) {
        await pause(AGAIN_MS, signal);
        res = await ask();
      }
    } catch (err) {
      log(`release.json failed: ${err && err.message}`);
      throw failure(OFFLINE, "offline");
    }
    // Only the newest test builds are kept.
    if (res.status === 404 && isTestVersion(version)) throw failure(TEST_GONE, "gone");
    if (res.status === 404) throw failure(NO_MANIFEST, "no-manifest");
    const json = res.ok ? await res.json().catch(() => null) : null;
    if (!json) {
      log(`release.json: unusable answer (HTTP ${res.status})`);
      throw failure(BUSY, "busy");
    }
    const manifest = parseManifest(json, version);
    if (!manifest) throw failure(NO_MANIFEST, "no-manifest");
    return manifest;
  }

  // One connection: `url` from byte `got.received` on, into `fh`, hashing as
  // it goes. Resolves when the server is done sending; throws "stopped" when
  // the connection broke off, which download() goes on from.
  async function receive(url, fh, file, got, signal, onChunk) {
    const from = got.received;
    const res = await fetch(url, {
      headers: { ...HEADERS, Accept: "application/octet-stream", ...(from ? { Range: `bytes=${from}-` } : {}) },
      credentials: "omit",
      cache: "no-store",
      signal,
    }).catch((err) => {
      if (signal.aborted) throw signal.reason;
      log(`download failed: ${err && err.message}`);
      throw failure(from ? STALLED : OFFLINE, from ? "stopped" : "offline");
    });
    if (!res.ok || !res.body) {
      log(`download: HTTP ${res.status}`);
      throw failure(BUSY, from ? "stopped" : "busy");
    }
    // Not the part that was asked for but the whole file: from the start.
    if (from && !(res.status === 206 && String(res.headers.get("content-range")).startsWith(`bytes ${from}-`))) {
      if (res.status === 206) throw failure(BUSY, "busy");
      await fh.truncate(0);
      got.received = 0;
      got.hash = crypto.createHash("sha256");
    }
    let writing = false; // whose error it is: the disk's or the connection's
    try {
      for await (const chunk of res.body) {
        if (signal.aborted) throw signal.reason;
        if (got.received + chunk.length > file.size) throw failure(MISMATCH, "mismatch");
        writing = true;
        await writeAll(fh, chunk, got.received);
        writing = false;
        got.hash.update(chunk);
        got.received += chunk.length;
        st.received = got.received;
        if (now() - lastProgress >= PROGRESS_MS) {
          lastProgress = now();
          set({});
        }
        onChunk();
      }
    } catch (err) {
      if (signal.aborted) throw signal.reason; // cancelled or stalled; the stream says neither
      if (writing || (err && err.code === "mismatch")) throw err;
      log(`download stopped: ${err && err.message}`);
      throw failure(STALLED, "stopped");
    }
    if (signal.aborted) throw signal.reason;
  }

  // At a place of its own, so a restart from byte 0 writes there too.
  async function writeAll(fh, chunk, position) {
    for (let done = 0; done < chunk.length; ) done += (await fh.write(chunk, done, chunk.length - done, position + done)).bytesWritten;
  }

  // Waits, unless cancelled.
  const pause = (ms, signal) =>
    new Promise((resolve, reject) => {
      if (signal.aborted) return reject(signal.reason);
      const cancelled = () => {
        clearTimer(timer);
        reject(signal.reason);
      };
      const timer = setTimer(() => {
        signal.removeEventListener("abort", cancelled);
        resolve(undefined);
      }, ms);
      signal.addEventListener("abort", cancelled, { once: true });
    });

  // Downloads `url` into `dest` (which must not exist) and checks it. A
  // connection that breaks off or stalls doesn't lose what came in: the next
  // one goes on from there.
  async function download(url, dest, file, signal) {
    const fh = await fs.open(dest, "wx", 0o600);
    const got = { received: 0, hash: crypto.createHash("sha256") };
    try {
      for (let failed = 0, most = 0, again = true; ; ) {
        const connection = new AbortController();
        const cancelled = () => connection.abort(signal.reason);
        if (signal.aborted) throw signal.reason;
        signal.addEventListener("abort", cancelled, { once: true });
        let stall = null;
        const restartStall = () => {
          if (stall) clearTimer(stall);
          stall = setTimer(() => connection.abort(failure(STALLED, "stalled")), STALL_MS);
        };
        restartStall();
        try {
          await receive(url, fh, file, got, connection.signal, restartStall);
          if (got.received >= file.size) break;
          throw failure(STALLED, "stopped"); // closed early, without an error
        } catch (err) {
          if (signal.aborted) throw signal.reason;
          if (again && err && err.code === "busy" && !got.received) {
            // A server of GitHub's that was out for a moment: once more.
            again = false;
            await pause(AGAIN_MS, signal);
            continue;
          }
          if (!err || !["stopped", "stalled"].includes(err.code)) throw err;
          if (got.received > most) failed = 0;
          most = Math.max(most, got.received);
          if (failed >= RETRY_MS.length) throw err;
          log(`download: going on from ${got.received} of ${file.size} bytes`);
          await pause(RETRY_MS[failed++], signal);
        } finally {
          if (stall) clearTimer(stall);
          signal.removeEventListener("abort", cancelled);
        }
      }
      // On the disk before it takes the old one's place: after a power cut
      // there would otherwise be an empty file, and no Kotoba to open.
      await fh.sync();
    } finally {
      await fh.close();
    }
    if (got.received !== file.size || got.hash.digest("hex") !== file.sha256) throw failure(MISMATCH, "mismatch");
  }

  const installerDir = path.join(tempDir, "kotoba-update");
  const swapFile = () => path.join(path.dirname(appImagePath), `.${path.basename(appImagePath)}.update`);

  // At startup: what earlier updates left. The Windows installer that made
  // this version (or was never run), or half an AppImage. An installer that
  // is still busy can't be deleted; the next start does it.
  let cleaning = Promise.resolve();
  function cleanup() {
    const left = kind === "nsis" ? installerDir : kind === "appimage" && appImagePath ? swapFile() : null;
    if (left) cleaning = fs.rm(left, { recursive: true, force: true }).catch((err) => log(`update leftovers stay for now: ${err && err.message}`));
    return cleaning;
  }

  // Moved or renamed since Kotoba was opened: a new file in the old place
  // would never be opened, and Kotoba would stay the old version.
  const checkStillThere = () =>
    fs.access(appImagePath).catch(() => {
      throw failure(MOVED, "moved");
    });

  // Where the download goes: next to the AppImage (so the rename is one
  // step on one filesystem), or the temp folder for the Windows installer.
  async function target(file) {
    if (kind === "appimage") {
      await checkStillThere();
      const dir = path.dirname(appImagePath);
      try {
        await fs.access(dir, nodeFs.constants.W_OK);
      } catch {
        throw failure(`Kotoba can't write to ${dir}, so it can't replace itself there. Download the new version instead.`, "unwritable");
      }
      return swapFile();
    }
    await fs.mkdir(installerDir, { recursive: true });
    return path.join(installerDir, file.name);
  }

  // Download, check and (AppImage) put in place `version`. Resolves to the
  // state; a failure is in it (`error`, and `code`: "unwritable" means
  // "show the link").
  async function install(version) {
    if (!canSelfInstall(kind)) throw new Error("this install can't update itself");
    if (typeof version !== "string" || !/^\d+\.\d+\.\d+(-dev\.\d+)?$/.test(version)) throw new Error("bad version");
    if (st.phase === "downloading") return state();
    if (ready && ready.version === version) {
      // Another version may have failed since, or a backup was made for this one.
      set({ phase: "ready", version, error: null, code: null });
      return state();
    }
    const ac = new AbortController();
    abort = ac;
    set({ phase: "downloading", version, received: 0, total: 0, error: null, code: null });
    let dest = null;
    try {
      await cleaning;
      const manifest = await getManifest(version, ac.signal);
      const file = manifest.files.find((f) => f.kind === kind);
      if (!file) throw failure(NO_FILE, "no-file");
      dest = await target(file);
      await fs.rm(dest, { force: true }); // a leftover from an earlier try
      set({ total: file.size });
      await download(`${downloadBase(version)}/${file.name}`, dest, file, ac.signal);
      if (kind === "appimage") {
        await checkStillThere();
        await fs.chmod(dest, 0o755);
        await fs.rename(dest, appImagePath);
        dest = null;
        log(`installed ${version} over ${appImagePath}`);
      } else {
        log(`downloaded and checked the ${version} installer`);
        // Another version downloaded before it won't be run any more.
        if (ready && ready.file && ready.file !== dest) await fs.rm(ready.file, { force: true }).catch(() => {});
      }
      ready = { version, file: dest };
      launched = false;
      set({ phase: "ready", received: file.size });
    } catch (err) {
      if (dest) await fs.rm(dest, { force: true }).catch(() => {});
      const e = /** @type {any} */ (err && /** @type {any} */ (err).code === "ENOSPC" ? failure(DISK_FULL, "disk-full") : err);
      const cancelled = ac.signal.aborted;
      log(`install ${version}: ${cancelled ? "cancelled" : e && e.message}`);
      set(cancelled ? resting() : { phase: "error", error: e.code ? e.message : BUSY, code: e.code || "busy" });
    } finally {
      if (abort === ac) abort = null;
    }
    return state();
  }

  function cancel() {
    if (abort) abort.abort(new Error("cancelled"));
    return state();
  }

  // Windows: run the checked installer, silently, per user, into the folder
  // Kotoba is installed in. `restart`: the installer starts the new version
  // when it is done. Called once Kotoba's processes have stopped. /D= must
  // come last and unquoted, so the arguments are passed as they are.
  // `onStarted(ok)`: whether it runs. Temp cleaners and virus scanners can
  // have taken or locked the file since it was checked.
  /** @param {{ restart: boolean, onStarted?: (ok: boolean) => void }} opts */
  function runInstaller({ restart, onStarted = () => {} }) {
    if (kind !== "nsis" || !ready || !ready.file || launched) return false;
    launched = true;
    const args = ["/S", "--updated", ...(restart ? ["--force-run"] : []), `/D=${path.dirname(execPath)}`];
    log(`running the ${ready.version} installer${restart ? " (restart)" : ""}`);
    let child;
    try {
      child = spawn(ready.file, args, { detached: true, stdio: "ignore", windowsVerbatimArguments: true });
    } catch (err) {
      log(`the installer didn't start: ${err && err.message}`);
      onStarted(false);
      return true;
    }
    if (child && typeof child.once === "function") {
      child.once("spawn", () => onStarted(true));
      child.once("error", (err) => {
        log(`the installer didn't start: ${err.message}`);
        onStarted(false);
      });
    }
    if (child && typeof child.unref === "function") child.unref();
    return true;
  }

  return {
    state,
    install,
    cleanup,
    cancel,
    // A step before the download (#320: "backup") or its failure, shown
    // like the installer's own.
    report: (patch) => set(patch.phase === "idle" ? resting() : patch),
    runInstaller,
    /** A checked version waits: installed (AppImage) or to be run (NSIS). */
    pending: () => (ready && !launched ? ready.version : null),
  };
}

module.exports = { createInstaller, installKind, canSelfInstall, parseManifest, downloadBase, KINDS, SELF_INSTALL };
