// The native Python runtime the api and the Kokoro engine run in (ADR
// 0028): one venv per (flavor, lock files) pair, built on first run by the
// bundled `uv` from the pinned, hashed requirement files in
// apps/desktop/runtime/ (scripts/lock-desktop-runtime.sh). Kotoba's own
// Python source isn't installed into it -- main.js puts it on PYTHONPATH
// -- so the venv only changes when the lock files do, and an app update
// that leaves them alone starts without downloading anything. One that
// changes them starts from a copy of the venv there is (seed()), so only the
// packages that changed are downloaded, not torch and all the rest again.
//
// Layout under `baseDir` (~/.local/share/kotoba/runtime):
//   python/         uv-managed CPython 3.12 (UV_PYTHON_INSTALL_DIR)
//   cache/          uv's download cache, deleted after a successful install
//   downloads/      the big wheels (torch, ...), resumable; deleted likewise
//   venv-<key>/     the venv; <key> = flavor + hash of the lock files
//   venv-<key>/.kotoba-ready   written last, only after a smoke import
//   models-<key>/   cpu: what the other voice models need on top (torch, ...),
//                   installed when one is first needed (createModelPackages)
//   venv-<key>/.kotoba-gpu-targets   rocm: the GPUs the venv was shrunk
//                   for (src/rocmprune.js); another GPU means a rebuild
// All shell-outs go through the injected `run` (src/run.js's run(), or a
// test double).
"use strict";

const crypto = require("node:crypto");
const childProcess = require("node:child_process");
const fs = require("node:fs");
const path = require("node:path");

const wheels = require("./wheels");
const rocmprune = require("./rocmprune");
const { classifySetupError } = require("./setupfailure");
const { createProgressReporter, formatBytes } = require("./progress");

// uv's --torch-backend value per flavor: picks the download.pytorch.org
// index the lock files' torch==2.9.1+<backend> wheels come from.
const TORCH_BACKEND = { cpu: "cpu", rocm: "rocm7.2", cuda: "cu130" };

// Run once after install: a venv that can't import these won't start.
// kokoro is only checked for, not imported: importing it outside the
// engine (which first swaps misaki.espeak for its espeak-ng subprocess
// shim) tries to load the GPL phonemizer, which is deliberately absent.
const BASE_IMPORTS =
  "import importlib.util, onnxruntime, misaki, spacy, en_core_web_sm, fastapi, uvicorn, " +
  "wtpsplit_lite, nltk, pypdfium2, pytesseract, lxml.etree";
const SMOKE_IMPORTS = `${BASE_IMPORTS}, torch; assert importlib.util.find_spec('kokoro'), 'kokoro is not installed'`;
// kittenml, like kokoro, can't be imported outside its engine.
const MODEL_SMOKE_IMPORTS =
  "import importlib.util, torch, transformers, scipy.signal, safetensors, faster_whisper; " +
  "assert importlib.util.find_spec('kittenml'), 'kittenml is not installed'";
// What the CPU's base (~85 small packages) and the voice models' part
// without torch come to as downloads.
const CPU_REST_WEIGHT = 220e6;
// What uv writes to disk while downloading those (measured 2026-12-27; the
// Japanese dictionary it builds after them comes on top).
const CPU_REST_WRITTEN = 1.1e9;
const MODELS_REST_WEIGHT = 190e6;
// The voice models' part as a whole, for Settings' "... download".
const MODEL_PACKAGES_MB = 380;

// Disk space a fresh setup of each flavor needs in the runtime folder
// (downloads, uv's cache and the venv; #253). ROCm: its venv measured
// 8.9 GB; CUDA and the CPU flavor are estimates from their downloads. The
// check before setup asks for this minus what an interrupted earlier
// attempt already put there, plus SPACE_MARGIN.
const SETUP_BYTES = { cpu: 1.5e9, cuda: 7e9, rocm: 9e9 };
const SPACE_MARGIN = 0.5e9;

const READY_MARKER = ".kotoba-ready";
const SEED_PREFIX = "seed-";
const MODELS_LOCK = "requirements-cpu-models.txt";

function runtimeKey(flavor, lockTexts) {
  const h = crypto.createHash("sha256");
  for (const t of lockTexts) h.update(t).update("\0");
  return `${flavor}-${h.digest("hex").slice(0, 12)}`;
}

// The lock file for a flavor: wheels are platform-specific, so Windows has
// its own (requirements-cpu-windows.txt; CPU only so far, ADR 0037).
// requirements-nodeps.txt (kokoro and two other engines' own packages) is
// for the GPU flavors: on a CPU Kokoro runs without it (ADR 41, 43).
function lockFileName(flavor, platform = process.platform) {
  return platform === "win32" ? `requirements-${flavor}-windows.txt` : `requirements-${flavor}.txt`;
}

// The interpreter a venv was made from: pyvenv.cfg's `home` (the directory
// holding the real python.exe; a venv's Scripts\python.exe only launches it).
function venvHome(venvDir) {
  const text = fs.readFileSync(path.join(venvDir, "pyvenv.cfg"), "utf8");
  const m = /^\s*home\s*=\s*(.+?)\s*$/m.exec(text);
  if (!m) throw new Error(`no home in ${path.join(venvDir, "pyvenv.cfg")}`);
  return m[1];
}

// Windows: torch (and other C++ wheels) need Microsoft's C++ runtime
// (msvcp140.dll, vcomp140.dll, ...), which a fresh Windows doesn't have
// and which the managed Python ships only part of (vcruntime140*.dll). The
// installer bundles it (resources/tools/vcruntime, from Microsoft's
// vc_redist, scripts/fetch-windows-tools.sh); it is copied next to the real
// python.exe, the one folder every DLL load in that process searches (an
// extension module's dependencies are not looked up on PATH). The bundled
// copy is the newer one, so it replaces the Python's own vcruntime140.dll:
// msvcp140 needs a vcruntime at least as new.
function installVcRuntime(vcRuntimeDir, pythonHome) {
  for (const name of fs.readdirSync(vcRuntimeDir)) {
    if (!name.toLowerCase().endsWith(".dll")) continue;
    const from = path.join(vcRuntimeDir, name);
    const to = path.join(pythonHome, name);
    // Already there (an update): a DLL in use can't be overwritten.
    if (fs.existsSync(to) && fs.readFileSync(from).equals(fs.readFileSync(to))) continue;
    fs.copyFileSync(from, to);
  }
}

// Windows: ends every process still running from `dir` (the runtime), with
// what it started. Kotoba 0.2.0's import workers stayed behind when the
// installer of a newer version closed the app; they lock the files an
// install has to replace (#119). Called before an install, when nothing of
// this app runs from there yet (and there is only one Kotoba at a time).
function winStopLeftovers(dir, spawnSync = childProcess.spawnSync) {
  const script =
    "Get-CimInstance Win32_Process | " +
    "Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($env:KOTOBA_LEFTOVERS_IN, [StringComparison]::OrdinalIgnoreCase) } | " +
    "ForEach-Object { taskkill /PID $_.ProcessId /T /F 2>$null | Out-Null; $_.ProcessId }";
  const r = spawnSync("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", script], {
    encoding: "utf8",
    windowsHide: true,
    timeout: 30_000,
    env: { ...process.env, KOTOBA_LEFTOVERS_IN: dir.endsWith("\\") ? dir : `${dir}\\` },
  });
  return (r.stdout || "").split(/\s+/).filter(Boolean).map(Number);
}

// The venv's interpreter: bin/python, or Scripts\python.exe on Windows.
function venvPython(venvDir, platform = process.platform) {
  return platform === "win32" ? path.join(venvDir, "Scripts", "python.exe") : path.join(venvDir, "bin", "python");
}

// What is installed in a venv, as "name==version".
function installedPackages(venvDir, platform) {
  const lib = path.join(venvDir, platform === "win32" ? "Lib" : "lib");
  if (!fs.existsSync(lib)) return new Set();
  const site = platform === "win32" ? path.join(lib, "site-packages") : path.join(lib, fs.readdirSync(lib).find((d) => d.startsWith("python3")) || "", "site-packages");
  const out = new Set();
  for (const name of fs.existsSync(site) ? fs.readdirSync(site) : []) {
    const m = /^(.+)-([^-]+)\.dist-info$/.exec(name);
    if (m) out.add(`${wheels.normalizeName(m[1])}==${m[2]}`);
  }
  return out;
}

// The big wheels of a lock file (without the ones in `have`), found on the PyTorch index, with sizes.
async function locateBig(lockText, { have = new Set(), backend, platform, fetchImpl, log, signal }) {
  const out = [];
  await Promise.all(
    wheels.bigEntries(lockText).filter((e) => !have.has(`${e.name}==${e.version}`)).map(async (entry) => {
      try {
        const hit = await wheels.locate(entry, { backend, platform, fetchImpl, signal });
        if (!hit) return;
        const size = await wheels.remoteSize(hit.url, { fetchImpl, signal });
        out.push({ entry, ...hit, size });
      } catch (err) {
        if (signal?.aborted) throw err;
        // Offline index, a proxy Node's fetch doesn't use, ...: uv gets
        // this package the ordinary way (and reports any real failure).
        log(`[runtime] no resumable download for ${entry.name}: ${err.message}`);
      }
    }),
  );
  // Lock-file order, so the bar moves the same way every time.
  return out.sort((a, b) => a.entry.start - b.entry.start);
}

// Downloads them, and returns the lock file uv should install from: the
// given one, or a copy that names the downloaded files.
async function downloadBig(big, { lockText, reqFile, key, downloadsDir, progress, fetchImpl, signal }) {
  const replaced = [];
  let doneBefore = 0;
  for (const b of big) {
    progress.stage("big", `Downloading ${b.entry.name} (${formatBytes(b.size)})…`);
    const file = path.join(downloadsDir, b.filename);
    await wheels.download({
      url: b.url,
      dest: file,
      sha256: b.sha256,
      fetchImpl,
      signal,
      onBytes: (n) => progress.bigBytes(doneBefore + Math.min(n, b.size || n)),
    });
    doneBefore += b.size || 0;
    progress.bigBytes(doneBefore);
    replaced.push({ entry: b.entry, file, sha256: b.sha256 });
  }
  progress.done("big");
  if (!replaced.length) return reqFile;
  const syncFile = path.join(downloadsDir, `requirements-${key}.txt`);
  fs.mkdirSync(downloadsDir, { recursive: true });
  fs.writeFileSync(syncFile, wheels.localLock(lockText, replaced));
  return syncFile;
}

// `vcRuntimeDir`: the bundled C++ runtime (Windows; null in dev mode, where
// the developer's own Windows is expected to have it). `gpuTargets`: the
// AMD chips found (rocmprune.detectTargets()); with the rocm flavor the
// venv keeps only their GPU kernels. [] keeps everything.
// The venv another flavor would use with the lock files here now, if it
// was fully installed: its name and when it was finished, else null.
function readyVenvOf(flavor, { baseDir, lockDir, platform }) {
  try {
    const files = [lockFileName(flavor, platform), ...(flavor === "cpu" ? [] : ["requirements-nodeps.txt"])];
    const key = runtimeKey(flavor, files.map((f) => fs.readFileSync(path.join(lockDir, f), "utf8")));
    const marker = path.join(baseDir, `venv-${key}`, READY_MARKER);
    if (fs.readFileSync(marker, "utf8").trim() !== key) return null;
    return { flavor, name: `venv-${key}`, finished: fs.statSync(marker).mtimeMs };
  } catch {
    return null;
  }
}

// Whether any runtime was ever completely installed here, of whatever flavor
// or version.
function hasRuntime(baseDir) {
  try {
    return fs.readdirSync(baseDir).some((d) => d.startsWith("venv-") && fs.existsSync(path.join(baseDir, d, READY_MARKER)));
  } catch {
    return false;
  }
}

// Free bytes for an unprivileged user on the disk holding `dir` (or its
// nearest existing parent); null when that can't be read.
function freeBytes(dir, statfs = fs.statfsSync) {
  let d = path.resolve(dir);
  for (;;) {
    try {
      const st = statfs(d);
      return Number(st.bavail) * Number(st.bsize);
    } catch (e) {
      const up = path.dirname(d);
      if (/** @type {any} */ (e).code !== "ENOENT" || up === d) return null;
      d = up;
    }
  }
}

// What the files under `dir` take up (0 if it doesn't exist). Symlinks
// are not followed.
function dirBytes(dir) {
  let total = 0;
  const todo = [dir];
  while (todo.length) {
    const d = /** @type {string} */ (todo.pop());
    let entries;
    try {
      entries = fs.readdirSync(d, { withFileTypes: true });
    } catch {
      continue;
    }
    for (const e of entries) {
      const p = path.join(d, e.name);
      if (e.isDirectory()) todo.push(p);
      else if (e.isFile()) {
        try {
          total += fs.lstatSync(p).size;
        } catch {}
      }
    }
  }
  return total;
}

// Throws an error with code KOTOBA_NO_SPACE (see src/setupfailure.js) when
// the disk with `baseDir` has less free space than setup still needs.
function checkSpace({ baseDir, needBytes, already = 0, statfs }) {
  const need = Math.max(0, needBytes - already) + SPACE_MARGIN;
  const free = freeBytes(baseDir, statfs);
  if (free === null || free >= need) return { needBytes: need, freeBytes: free };
  throw Object.assign(new Error(`Not enough free space in ${baseDir}: setup needs about ${formatBytes(need)}, the disk has ${formatBytes(free)} free`), {
    code: "KOTOBA_NO_SPACE",
    needBytes: need,
    freeBytes: free,
    dir: baseDir,
  });
}

function createRuntime({
  baseDir,
  flavor,
  lockDir,
  uv,
  run,
  platform = process.platform,
  fetchImpl = globalThis.fetch,
  log = console.log,
  vcRuntimeDir = null,
  stopLeftovers = platform === "win32" ? winStopLeftovers : null,
  gpuTargets = [],
  pruneImpl = rocmprune.prune,
  statfs = fs.statfsSync,
}) {
  if (!TORCH_BACKEND[flavor]) throw new Error(`unknown runtime flavor: ${flavor}`);
  const reqFile = path.join(lockDir, lockFileName(flavor, platform));
  const nodepsFile = path.join(lockDir, "requirements-nodeps.txt");
  const small = flavor === "cpu";
  const key = runtimeKey(flavor, [reqFile, ...(small ? [] : [nodepsFile])].map((f) => fs.readFileSync(f, "utf8")));
  const venvDir = path.join(baseDir, `venv-${key}`);
  const python = venvPython(venvDir, platform);
  const cacheDir = path.join(baseDir, "cache");
  const downloadsDir = path.join(baseDir, "downloads");
  const modelsName = small ? modelPackagesName(lockDir) : null;
  const shrinkFor = flavor === "rocm" && platform === "linux" ? [...gpuTargets] : [];

  // UV_NO_CONFIG: ignore any uv.toml/pyproject the user has lying around.
  // --managed-python below: never pick up the system Python, whose
  // version and build we don't control.
  const uvEnv = {
    UV_PYTHON_INSTALL_DIR: path.join(baseDir, "python"),
    UV_CACHE_DIR: cacheDir,
    UV_NO_CONFIG: "1",
  };

  function isReady() {
    try {
      if (fs.readFileSync(path.join(venvDir, READY_MARKER), "utf8").trim() !== key) return false;
    } catch {
      return false;
    }
    // Shrunk for other GPUs than the ones here now (a new card): the
    // kernels for this one are gone, so the venv has to be rebuilt.
    const info = rocmprune.prunedInfo(venvDir);
    return !info || rocmprune.servesTargets(info, shrinkFor);
  }

  // Shrinks a ready venv that was installed before shrinking existed (or
  // before this GPU was detected). Best effort, never fails startup: only
  // files for other GPUs are deleted, so stopping halfway leaves a venv
  // that still works, and the marker is written last. Returns the bytes
  // freed (0 if there was nothing to do).
  function shrink() {
    if (!shrinkFor.length || !isReady() || rocmprune.prunedInfo(venvDir)) return 0;
    try {
      return pruneImpl(venvDir, shrinkFor);
    } catch (e) {
      log(`[runtime] couldn't shrink the ROCm runtime: ${e.message}`);
      return 0;
    }
  }

  async function step(args, onLine, what, reusedVenv = false, onSpawn = undefined) {
    const result = await run(uv, args, { env: uvEnv, onLine: onLine || undefined, onSpawn });
    if (result.code !== 0) {
      // The tail holds uv's error, after a long list of downloads.
      throw Object.assign(new Error(`${what} failed (exit ${result.code}):\n${result.out.slice(-6000)}`), { reusedVenv });
    }
  }

  // Builds the venv, picking up where an interrupted earlier attempt
  // stopped (the app closed mid-install): the big wheels resume from their
  // `.part` files (src/wheels.js), uv's cache still holds every other wheel
  // it finished, and a venv that already exists is synced in place rather
  // than wiped. Only if that reused venv then fails the smoke import is it
  // rebuilt from scratch, once (from the same downloads, so that's quick).
  //
  // onProgress({ fraction, text, detail, resumed }) is throttled; fraction
  // goes 0..1 over the whole install. `signal` aborts the downloads (uv and
  // python children are stopped by run.js's killAll). `afterBytes`: what is
  // downloaded after this on the same bar (src/setupmodels.js).
  /** @param {{ onProgress?: (p: { fraction: number, text: string, detail: string, resumed: boolean }) => void, signal?: AbortSignal, afterBytes?: number }} [options] */
  async function install({ onProgress = () => {}, signal, afterBytes = 0 } = {}) {
    const partial = hasPartialInstall();
    // Also after an interrupted try with a shrunk venv, which can't be told
    // from one that lacks files (see installOnce).
    const seeded = (!fs.existsSync(python) || !!rocmprune.prunedInfo(venvDir)) && seed();
    const progress = createProgressReporter(onProgress, {
      resumed: partial,
      afterBytes,
      ...(small ? { restWeight: CPU_REST_WEIGHT } : {}),
    });
    // Before anything is downloaded: a disk that can't hold the runtime is
    // said up front, not after minutes of downloading (#253).
    const already = [venvDir, downloadsDir, cacheDir, path.join(baseDir, "python")].reduce((n, d) => n + dirBytes(d), 0);
    checkSpace({ baseDir, needBytes: SETUP_BYTES[flavor], already, statfs });
    const stopped = stopLeftovers ? stopLeftovers(baseDir) : [];
    if (stopped.length) log(`[runtime] stopped processes an earlier Kotoba left running: ${stopped.join(", ")}`);
    try {
      await installOnce(progress, signal, false, partial || seeded, seeded);
    } catch (err) {
      // No connection, a full disk, ...: building it all again wouldn't help,
      // and would throw away what is there.
      if (!err.reusedVenv || signal?.aborted || classifySetupError(err) !== "other") throw err;
      progress.note("Repairing the half-finished install…");
      await installOnce(progress, signal, true);
    }
    progress.flush();
  }

  // The newest finished venv of this flavor, from other lock files.
  function previousVenv() {
    const found = [];
    for (const name of fs.existsSync(baseDir) ? fs.readdirSync(baseDir) : []) {
      if (!name.startsWith(`venv-${flavor}-`) || name === `venv-${key}`) continue;
      try {
        const dir = path.join(baseDir, name);
        const marker = path.join(dir, READY_MARKER);
        if (fs.readFileSync(marker, "utf8").trim() !== name.slice("venv-".length)) continue;
        // Shrunk for other GPUs than the ones here now: it lacks their files.
        const info = rocmprune.prunedInfo(dir);
        if (info && !rocmprune.servesTargets(info, shrinkFor)) continue;
        found.push({ dir, finished: fs.statSync(marker).mtimeMs });
      } catch {
        // never finished
      }
    }
    return found.sort((a, b) => b.finished - a.finished)[0]?.dir ?? null;
  }

  // Makes the venv out of the previous version's: hard links, so it takes no
  // time or space, and the old one stays as it is (uv replaces files, it
  // doesn't write into them; what Kotoba itself writes to is copied). Put
  // together under another name first, so half a copy is never used. False
  // when there is none or it can't be done: then everything is downloaded.
  function seed() {
    const from = previousVenv();
    if (!from) return false;
    const half = path.join(baseDir, `${SEED_PREFIX}${key}`);
    const link = (src, dest) => {
      const st = fs.lstatSync(src);
      if (st.isSymbolicLink()) fs.symlinkSync(fs.readlinkSync(src), dest);
      else if (st.isDirectory()) {
        fs.mkdirSync(dest);
        for (const name of fs.readdirSync(src)) link(path.join(src, name), path.join(dest, name));
      } else fs.linkSync(src, dest);
    };
    try {
      fs.rmSync(half, { recursive: true, force: true });
      fs.mkdirSync(half);
      for (const name of fs.readdirSync(from)) {
        if (name === READY_MARKER) continue;
        const src = path.join(from, name);
        if (fs.lstatSync(src).isFile()) fs.copyFileSync(src, path.join(half, name));
        else link(src, path.join(half, name));
      }
      if (!fs.existsSync(venvPython(half, platform))) throw new Error("its Python is gone");
      fs.rmSync(venvDir, { recursive: true, force: true });
      fs.renameSync(half, venvDir);
      log(`[runtime] starting from ${path.basename(from)}: only what changed is downloaded`);
      return true;
    } catch (err) {
      fs.rmSync(half, { recursive: true, force: true });
      log(`[runtime] can't start from ${path.basename(from)}: ${err.message}`);
      return false;
    }
  }

  // Leftovers of an earlier, interrupted install.
  function hasPartialInstall() {
    return fs.existsSync(venvDir) || fs.existsSync(downloadsDir) || fs.existsSync(cacheDir);
  }

  async function installOnce(progress, signal, fresh, partial = true, seeded = false) {
    fs.mkdirSync(baseDir, { recursive: true });
    // A shrunk venv is never reused: uv's metadata still lists the files
    // that were deleted, so syncing wouldn't bring them back. Except one
    // just made from the previous venv, shrunk for this very GPU.
    const reuse = !fresh && fs.existsSync(python) && (seeded || !rocmprune.prunedInfo(venvDir));
    if (!reuse) fs.rmSync(venvDir, { recursive: true, force: true });

    // 1. The big wheels, resumable. Sizes first, so the bar is right from
    // the start; a lookup that fails leaves the package to uv.
    progress.stage("lookup", "Getting ready to download…");
    const lockText = fs.readFileSync(reqFile, "utf8");
    // Also on the next try after a sync that failed (no connection).
    const have = reuse ? installedPackages(venvDir, platform) : new Set();
    const big = await locateBig(lockText, { have, backend: TORCH_BACKEND[flavor], platform, fetchImpl, log, signal });
    progress.setBigTotal(big.reduce((n, b) => n + (b.size || 0), 0));

    // 2. Python itself and the venv (uv downloads CPython once).
    progress.stage("python", "Setting up Python…");
    if (!reuse) {
      await step(["venv", "--quiet", "--python", "3.12", "--managed-python", venvDir], null, "Creating the Python environment");
    }
    // Also on a reused venv: an install interrupted right after creating it
    // may not have copied the DLLs yet (copying again is harmless).
    if (platform === "win32" && vcRuntimeDir) installVcRuntime(vcRuntimeDir, venvHome(venvDir));
    progress.done("python");

    const syncFile = await downloadBig(big, { lockText, reqFile, key, downloadsDir, progress, fetchImpl, signal });

    // 3. Everything else, through uv (its cache is the resume).
    progress.stage("rest", "Looking up Python packages…");
    await step(
      ["pip", "sync", "--python", python, "--require-hashes", "--torch-backend", TORCH_BACKEND[flavor], syncFile],
      (line) => progress.uvLine(line),
      "Installing Python packages",
      reuse,
      // Not when resuming: how much is still to be written isn't known then.
      small && !partial ? (child) => watchWritten(child, (n) => progress.written(n / CPU_REST_WRITTEN), { platform }) : undefined,
    );
    if (!small) {
      progress.stage("finish", "Installing Kokoro…");
      await step(
        ["pip", "install", "--python", python, "--require-hashes", "--no-deps", "-r", nodepsFile],
        null,
        "Installing Kokoro",
        reuse,
      );
    }
    if (shrinkFor.length) {
      progress.stage("finish", "Removing GPU code this computer doesn't need…");
      const freed = pruneImpl(venvDir, shrinkFor);
      log(`[runtime] kept GPU kernels for ${shrinkFor.join(", ")} only; freed ${formatBytes(freed)}`);
    }
    progress.stage("finish", "Checking the installation…");
    const smoke = await run(python, ["-c", small ? BASE_IMPORTS : SMOKE_IMPORTS], {});
    if (smoke.code !== 0) {
      throw Object.assign(new Error(`The installed Python environment doesn't work:\n${smoke.out.slice(-2000)}`), { reusedVenv: reuse });
    }
    fs.writeFileSync(path.join(venvDir, READY_MARKER), `${key}\n`);
    progress.done("finish");
  }

  // Removes venvs for older lock files and other flavors (but see below), the voice models'
  // packages of another flavor or lock file, the finished big
  // wheels (downloads/), and uv's download cache (several GB for rocm, and nothing reads it once the venv exists).
  // Best effort, run on every start: on Windows a file uv has just written
  // can stay locked for a moment (Defender scans it), and rmSync then
  // throws EPERM. That must never fail startup -- retry briefly, give up
  // quietly, and the next start tries again. Returns what it couldn't remove.
  //
  // One other runtime stays (#201): the newest fully installed venv of
  // another flavor, if it still matches its lock files, so switching
  // "Speech engine runs on" back doesn't download it again. When that is
  // the cpu one, its voice models' packages stay with it.
  //
  // `installing`: the venv of another flavor that is being installed next to
  // this one (src/gpusetup.js). It stays, with the downloads for it.
  /** @param {{ rm?: Function, installing?: string | null }} [options] */
  function gc({ rm = fs.rmSync, installing = null } = {}) {
    let entries = [];
    try {
      entries = fs.readdirSync(baseDir);
    } catch {
      return [];
    }
    const other = Object.keys(TORCH_BACKEND)
      .filter((f) => f !== flavor)
      .map((f) => readyVenvOf(f, { baseDir, lockDir, platform }))
      .filter((v) => v !== null)
      .sort((a, b) => b.finished - a.finished)[0];
    const keepVenvs = new Set([`venv-${key}`, ...(other ? [other.name] : []), ...(installing ? [installing] : [])]);
    let keepModels = modelsName;
    if (!keepModels && other && other.flavor === "cpu") {
      try {
        keepModels = modelPackagesName(lockDir);
      } catch {
        keepModels = null;
      }
    }
    const failed = [];
    for (const name of entries) {
      const oldModels = name.startsWith("models-") && !(keepModels && name.startsWith(keepModels));
      if (name.startsWith(SEED_PREFIX) || (name.startsWith("venv-") && !keepVenvs.has(name)) || oldModels || (!installing && (name === "cache" || name === "downloads"))) {
        try {
          rm(path.join(baseDir, name), { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
        } catch (e) {
          failed.push(`${name}: ${e.code || e.message}`);
        }
      }
    }
    return failed;
  }

  return { key, venvDir, python, isReady, install, gc, shrink, setupBytes: SETUP_BYTES[flavor] + SPACE_MARGIN };
}

/** Calls `cb` with what a running process has written so far, in bytes, until
 * it exits. Linux only: elsewhere nothing is reported. */
function watchWritten(child, cb, { platform = process.platform, pollMs = 500, read = fs.readFileSync } = {}) {
  if (platform !== "linux" || !child.pid) return;
  const timer = setInterval(() => {
    try {
      const m = /^wchar: (\d+)$/m.exec(String(read(`/proc/${child.pid}/io`, "utf8")));
      if (m) cb(Number(m[1]));
    } catch {
      // it just exited
    }
  }, pollMs);
  child.once("close", () => clearInterval(timer));
  child.once("error", () => clearInterval(timer));
}

function modelPackagesName(lockDir) {
  return `models-${runtimeKey("cpu", [fs.readFileSync(path.join(lockDir, MODELS_LOCK), "utf8")])}`;
}

// CPU flavor: the packages the voice models other than Kokoro need on top of
// the base venv (ADR 43), in a folder of their own that only those engines
// get on their PYTHONPATH. So nothing changes in the venv the api and Kokoro
// are running from, and a base update leaves this part alone. Its versions
// are locked together with the base's (scripts/lock-desktop-runtime.sh).
// `python` is the base venv's. Work in progress (downloads, uv's cache) is
// kept in `<dir>.partial`, so an interrupted install carries on.
function createModelPackages({ baseDir, lockDir, uv, run, python, fetchImpl = globalThis.fetch, log = console.log }) {
  const reqFile = path.join(lockDir, MODELS_LOCK);
  const name = modelPackagesName(lockDir);
  const dir = path.join(baseDir, name);
  const workDir = `${dir}.partial`;

  function isReady() {
    try {
      return fs.readFileSync(path.join(dir, READY_MARKER), "utf8").trim() === name;
    } catch {
      return false;
    }
  }

  /** @param {{ onProgress?: (p: { fraction: number, text: string, detail: string, resumed: boolean }) => void, signal?: AbortSignal }} [options] */
  async function install({ onProgress = () => {}, signal } = {}) {
    const downloadsDir = path.join(workDir, "downloads");
    const progress = createProgressReporter(onProgress, {
      resumed: fs.existsSync(workDir),
      pythonWeight: 0,
      restWeight: MODELS_REST_WEIGHT,
    });
    const failed = (what, r) => new Error(`${what} failed (exit ${r.code}):\n${r.out.slice(-2000)}`);
    // uv doesn't repair a half-filled --target folder; its cache makes
    // filling it again quick.
    fs.rmSync(dir, { recursive: true, force: true });
    fs.mkdirSync(workDir, { recursive: true });
    progress.stage("lookup", "Getting ready to download…");
    const lockText = fs.readFileSync(reqFile, "utf8");
    const big = await locateBig(lockText, { backend: TORCH_BACKEND.cpu, platform: "linux", fetchImpl, log, signal });
    progress.setBigTotal(big.reduce((n, b) => n + (b.size || 0), 0));
    const file = await downloadBig(big, { lockText, reqFile, key: name, downloadsDir, progress, fetchImpl, signal });
    signal?.throwIfAborted();
    progress.stage("rest", "Looking up Python packages…");
    const r = await run(
      uv,
      ["pip", "install", "--python", python, "--target", dir, "--no-deps", "--require-hashes", "--torch-backend", TORCH_BACKEND.cpu, "-r", file],
      { env: { UV_CACHE_DIR: path.join(workDir, "cache"), UV_NO_CONFIG: "1" }, onLine: (line) => progress.uvLine(line) },
    );
    if (r.code !== 0) throw failed("Installing Python packages", r);
    progress.stage("finish", "Checking the installation…");
    const smoke = await run(python, ["-c", MODEL_SMOKE_IMPORTS], { env: { PYTHONPATH: dir } });
    if (smoke.code !== 0) throw failed("Checking the installed packages", smoke);
    fs.writeFileSync(path.join(dir, READY_MARKER), `${name}\n`);
    fs.rmSync(workDir, { recursive: true, force: true });
    progress.done("finish");
  }

  return { dir, isReady, install, downloadMb: MODEL_PACKAGES_MB };
}

module.exports = {
  winStopLeftovers,
  createModelPackages,
  createRuntime,
  hasRuntime,
  runtimeKey,
  lockFileName,
  venvPython,
  venvHome,
  installVcRuntime,
  TORCH_BACKEND,
  SMOKE_IMPORTS,
  SETUP_BYTES,
  SPACE_MARGIN,
  checkSpace,
  freeBytes,
  dirBytes,
  watchWritten,
};
