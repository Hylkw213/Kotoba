// The native Python runtime the api and the Kokoro engine run in (ADR
// 0028): one venv per (flavor, lock files) pair, built on first run by the
// bundled `uv` from the pinned, hashed requirement files in
// apps/desktop/runtime/ (scripts/lock-desktop-runtime.sh). Kotoba's own
// Python source isn't installed into it -- main.js puts it on PYTHONPATH
// -- so the venv only changes when the lock files do, and an app update
// that leaves them alone starts without downloading anything.
//
// Layout under `baseDir` (~/.local/share/kotoba/runtime):
//   python/         uv-managed CPython 3.12 (UV_PYTHON_INSTALL_DIR)
//   cache/          uv's download cache, deleted after a successful install
//   venv-<key>/     the venv; <key> = flavor + hash of the lock files
//   venv-<key>/.kotoba-ready   written last, only after a smoke import
// All shell-outs go through the injected `run` (src/run.js's run(), or a
// test double).
"use strict";

const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");

// uv's --torch-backend value per flavor: picks the download.pytorch.org
// index the lock files' torch==2.9.1+<backend> wheels come from.
const TORCH_BACKEND = { cpu: "cpu", rocm: "rocm6.4", cuda: "cu128" };

// Run once after install: a venv that can't import these won't start.
// kokoro is only checked for, not imported: importing it outside the
// engine (which first swaps misaki.espeak for its espeak-ng subprocess
// shim) tries to load the GPL phonemizer, which is deliberately absent.
const SMOKE_IMPORTS =
  "import importlib.util, torch, torchaudio, misaki, spacy, en_core_web_sm, fastapi, uvicorn, " +
  "wtpsplit_lite, nltk, pypdfium2, pytesseract, lxml.etree; " +
  "assert importlib.util.find_spec('kokoro'), 'kokoro is not installed'";

const READY_MARKER = ".kotoba-ready";

function runtimeKey(flavor, lockTexts) {
  const h = crypto.createHash("sha256");
  for (const t of lockTexts) h.update(t).update("\0");
  return `${flavor}-${h.digest("hex").slice(0, 12)}`;
}

// The lock file for a flavor: wheels are platform-specific, so Windows has
// its own (requirements-cpu-windows.txt; CPU only so far, ADR 0037).
// requirements-nodeps.txt (kokoro, a pure-Python wheel) is shared.
function lockFileName(flavor, platform = process.platform) {
  return platform === "win32" ? `requirements-${flavor}-windows.txt` : `requirements-${flavor}.txt`;
}

// The venv's interpreter: bin/python, or Scripts\python.exe on Windows.
function venvPython(venvDir, platform = process.platform) {
  return platform === "win32" ? path.join(venvDir, "Scripts", "python.exe") : path.join(venvDir, "bin", "python");
}

function createRuntime({ baseDir, flavor, lockDir, uv, run, platform = process.platform }) {
  if (!TORCH_BACKEND[flavor]) throw new Error(`unknown runtime flavor: ${flavor}`);
  const reqFile = path.join(lockDir, lockFileName(flavor, platform));
  const nodepsFile = path.join(lockDir, "requirements-nodeps.txt");
  const key = runtimeKey(flavor, [fs.readFileSync(reqFile, "utf8"), fs.readFileSync(nodepsFile, "utf8")]);
  const venvDir = path.join(baseDir, `venv-${key}`);
  const python = venvPython(venvDir, platform);
  const cacheDir = path.join(baseDir, "cache");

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
      return fs.readFileSync(path.join(venvDir, READY_MARKER), "utf8").trim() === key;
    } catch {
      return false;
    }
  }

  async function step(args, onLine, what) {
    const result = await run(uv, args, { env: uvEnv, onLine });
    if (result.code !== 0) {
      throw new Error(`${what} failed (exit ${result.code}):\n${result.out.slice(-2000)}`);
    }
  }

  // Builds the venv from scratch. A half-built venv from an interrupted
  // earlier attempt has no ready marker and is wiped first.
  async function install(onLine) {
    fs.rmSync(venvDir, { recursive: true, force: true });
    fs.mkdirSync(baseDir, { recursive: true });
    await step(["venv", "--quiet", "--python", "3.12", "--managed-python", venvDir], onLine, "Creating the Python environment");
    await step(
      ["pip", "sync", "--python", python, "--require-hashes", "--torch-backend", TORCH_BACKEND[flavor], reqFile],
      onLine,
      "Installing Python packages",
    );
    await step(
      ["pip", "install", "--python", python, "--require-hashes", "--no-deps", "-r", nodepsFile],
      onLine,
      "Installing Kokoro",
    );
    const smoke = await run(python, ["-c", SMOKE_IMPORTS], {});
    if (smoke.code !== 0) {
      throw new Error(`The installed Python environment doesn't work:\n${smoke.out.slice(-2000)}`);
    }
    fs.writeFileSync(path.join(venvDir, READY_MARKER), `${key}\n`);
  }

  // Removes venvs for other flavors / older lock files, and uv's download
  // cache (several GB for rocm, and nothing reads it once the venv exists).
  // Best effort, run on every start: on Windows a file uv has just written
  // can stay locked for a moment (Defender scans it), and rmSync then
  // throws EPERM. That must never fail startup -- retry briefly, give up
  // quietly, and the next start tries again. Returns what it couldn't remove.
  function gc({ rm = fs.rmSync } = {}) {
    let entries = [];
    try {
      entries = fs.readdirSync(baseDir);
    } catch {
      return [];
    }
    const failed = [];
    for (const name of entries) {
      if ((name.startsWith("venv-") && name !== `venv-${key}`) || name === "cache") {
        try {
          rm(path.join(baseDir, name), { recursive: true, force: true, maxRetries: 10, retryDelay: 200 });
        } catch (e) {
          failed.push(`${name}: ${e.code || e.message}`);
        }
      }
    }
    return failed;
  }

  return { key, venvDir, python, isReady, install, gc };
}

module.exports = { createRuntime, runtimeKey, lockFileName, venvPython, TORCH_BACKEND, SMOKE_IMPORTS };
