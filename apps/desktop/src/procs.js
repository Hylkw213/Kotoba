// Lifecycle of the native processes the app runs while its window is
// open (ADR 0028; replaces the compose stack): the api, which the window
// waits for, and the engines, which src/engines.js starts after it (on
// Windows the Kokoro engine starts with the api), each listening on a unix socket, not a TCP port (ADR 0030). The
// window reaches the api through the kotoba:// scheme handler
// (src/scheme.js). Both are the runtime venv's python with Kotoba's source
// on PYTHONPATH. `spawn`, `kill`, `readCmdline`, `isAlive` and `healthGet`
// are injected so tests never start a real process.
"use strict";

const fs = require("node:fs");
const path = require("node:path");
const childProcess = require("node:child_process");

const { getOverSocket, UPSTREAM_HOST } = require("./scheme");
const { isTcp, tcpUrl } = require("./endpoint");
const { engineModule, engineName, alwaysRuns } = require("./enginelist");

const LOG_LINES = 200;
// Each process's log is kept under this size (#244): past it, the log so
// far becomes `<name>.log.1` (replacing the one before) and `<name>.log`
// starts again. A loop that logs a traceback per try can't fill the disk.
const LOG_MAX_BYTES = 20 * 1024 * 1024;

// What a process listening on a port it picked itself prints first
// (engines/common/listen.py, apps/api/app/serve.py; Windows, ADR 0037).
const LISTENING_RE = /^KOTOBA_LISTENING port=(\d+)\s*$/;
// How long up() waits for the engine to report its port before giving up
// on starting the api (python startup only: the port is bound before the
// slow imports, but a first start under a virus scanner can take a while).
const PORT_WAIT_MS = 120_000;

function defaultReadCmdline(pid) {
  try {
    return fs.readFileSync(`/proc/${pid}/cmdline`, "utf8").split("\0").join(" ");
  } catch {
    return null; // not running (or not ours to read)
  }
}

// True until the process has closed its files, i.e. until every one of its
// threads is gone or a zombie. Neither "cmdline is empty" nor "the main
// thread is a zombie" is enough: the kernel drops a dying process's memory
// (emptying cmdline) before closing its files, and the main thread of a
// multi-threaded process turns zombie while the others are still exiting
// with the shared file table -- sockets included -- open. With a GPU
// context that teardown can take seconds.
function defaultIsAlive(pid) {
  let tids;
  try {
    tids = fs.readdirSync(`/proc/${pid}/task`);
  } catch {
    return false; // gone
  }
  return tids.some((tid) => {
    try {
      const stat = fs.readFileSync(`/proc/${pid}/task/${tid}/stat`, "utf8");
      return stat[stat.lastIndexOf(")") + 2] !== "Z";
    } catch {
      return false;
    }
  });
}

// Windows has no /proc: the command line comes from WMI (PowerShell, ~1 s,
// only run when a pid file from a crashed earlier run exists).
function winReadCmdline(pid, spawnSync = childProcess.spawnSync) {
  if (!Number.isInteger(pid)) return null;
  const r = spawnSync("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", `(Get-CimInstance Win32_Process -Filter "ProcessId=${pid}").CommandLine`], { encoding: "utf8", windowsHide: true, timeout: 15_000 });
  const out = (r.stdout || "").trim();
  return r.status === 0 && out ? out : null;
}

function winIsAlive(pid) {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

// Windows has neither process groups nor SIGTERM: kill the process and
// everything it started (uvicorn's workers, ffmpeg) at once with taskkill
// /T /F. That is a hard stop, like SIGKILL -- the api's SQLite writes are
// transactional and an interrupted job is picked up again on the next
// start, exactly as after a crash (ADR 0037). down() asks the api to exit
// cleanly first (`requestApiShutdown`), so this mostly hits the engines.
function winKillTree(pid, spawnSync = childProcess.spawnSync) {
  const r = spawnSync("taskkill", ["/PID", String(pid), "/T", "/F"], { windowsHide: true, timeout: 15_000 });
  if (r.status !== 0) throw new Error(`taskkill ${pid} exited ${r.status}`);
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// Windows' Python otherwise reads and writes files in the system's old code
// page (cp1252), which broke Kokoro's config there (#119). Linux has UTF-8.
const PYTHON_ENV = { PYTHONUTF8: "1" };

// ROCm settings carried over from compose.gpu.yml's engine-kokoro block;
// the container-only parts (devices, group_add, seccomp, ipc, shm_size)
// have no native equivalent and aren't needed. "cuda" is how ROCm torch
// names the GPU device.
const ROCM_ENV = {
  ENGINE_DEVICE: "cuda",
  MIOPEN_FIND_MODE: "FAST",
  // No TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL: the experimental attention
  // kernels hung the GPU (engines/common/rocm.py), and engines use standard
  // attention on ROCm anyway.
  ROCBLAS_USE_HIPBLASLT: "0",
};

// NVIDIA (CUDA torch): just the device. Untested on real hardware.
const CUDA_ENV = { ENGINE_DEVICE: "cuda" };
const DEVICE_ENV = { rocm: ROCM_ENV, cuda: CUDA_ENV };

// The engine process spec for one endpoint (src/endpoint.js: a socket path,
// or a loopback port on Windows). `engineId` and
// `name` are from src/enginelist.js: Kokoro, or a
// voice model (ADR 0038) that the api wants running. `modelPackages` is the folder
// with what those need and Kokoro doesn't (CPU flavor, ADR 43), or null.
function engineSpec({ python, sock, engineId = "kokoro", name = engineName(engineId), pythonPath, modelPackages = null, flavor, dataDir, modelsDir, homeDir, token, baseEnv = {} }) {
  return {
    name,
    // A loopback port 0 is filled in by procs once the engine reports the
    // port it bound (see LISTENING_RE).
    ...(isTcp(sock) ? { endpoint: sock } : {}),
    cmd: python,
    args: ["-m", "common.run"],
    env: {
      ...baseEnv,
      ...PYTHON_ENV,
      PYTHONPATH: modelPackages && !alwaysRuns(engineId) ? [pythonPath, modelPackages].join(path.delimiter) : pythonPath,
      HF_HOME: path.join(modelsDir, "hf"),
      // No other program uses that cache: the engine may remove what it no
      // longer needs from it.
      KOTOBA_OWN_MODELS: "1",
      // Same token as the api's: the api sends it with every engine request,
      // the engine requires it from the api.
      ...(token ? { ENGINE_TOKEN: token } : {}),
      ENGINE_MODULE: engineModule(engineId),
      ...(isTcp(sock) ? { ENGINE_HOST: sock.host, ENGINE_PORT: String(sock.port) } : { ENGINE_UDS: sock }),
      // The api's engine client sends `Host: kotoba` (see ENGINE_URL_KOKORO).
      ENGINE_ALLOWED_HOSTS: UPSTREAM_HOST,
      ...(DEVICE_ENV[flavor] || { ENGINE_DEVICE: "cpu" }),
      // Speaks on the CPU until the graphics card is ready, which takes longer
      // (ADR 0056). Not the extra ones: they are only there for the card.
      ...(DEVICE_ENV[flavor] && name === engineName("kokoro") ? { KOTOBA_CPU_FIRST: "1" } : {}),
    },
  };
}

// The process specs at launch: the api, which is all the window needs (ADR
// 0056), and on Windows ONE engine before it (below). `baseEnv` is the
// app's own environment, so things like HSA_OVERRIDE_GFX_VERSION or HF_TOKEN
// a user has set still reach the engine. `reload` (dev mode only) is
// `{ apiDirs }`: the api then runs under `uvicorn --reload` watching those
// directories (the engine isn't reloaded: that would drop its loaded model).
// A reload also passes `--timeout-graceful-shutdown 1`, since the window's
// endless SSE stream would otherwise block the api restart forever.
//
// The engine, and more of them (one per book prepared at once, GPU flavor
// only), are started and stopped while the app runs by src/engines.js; the api
// learns each change through `PUT /api/engines/<id>/pool`.
//
// On Windows the endpoints are loopback ports, normally port 0: each
// process binds a free port itself, first thing, and reports it (ADR 0037;
// picking it here and binding it in python seconds later left it free for
// another program to take). The api is then started only once the engine
// has reported its port (`waitFor`), since its ENGINE_URL_KOKORO names it.
// Only `reload` (dev) still needs a fixed api port: uvicorn --reload.
//
// `later` ({ sitePackages }): the voice and the text models are still being
// downloaded (ADR 0058); `sitePackages` is where the packages will be that
// `python` doesn't have, or null.
//
// `cardLater`: on the CPU only until the graphics card's runtime is there.
//
// `modelSocks` ({ engineId: socket }) are the voice model engines offered
// here (src/enginelist.js): the api gets each one's socket up front, and
// KOTOBA_ENGINES / KOTOBA_DEVICE tell it which models to show at all.
function processSpecs({ python, apiSock, engineSock, pythonPath, flavor, dataDir, modelsDir, staticDir, homeDir, token, baseEnv = {}, reload = null, logDir = null, appVersion = null, modelSocks = {}, later = null, cardLater = false }) {
  const selfPicked = (ep) => isTcp(ep) && ep.port === 0;
  const apiArgs = !reload && (selfPicked(apiSock) || !isTcp(apiSock))
    ? ["-m", "app.serve", ...(isTcp(apiSock) ? ["--host", apiSock.host] : ["--uds", apiSock])]
    : ["-m", "uvicorn", "app.main:app", ...(isTcp(apiSock) ? ["--host", apiSock.host, "--port", String(apiSock.port)] : ["--uds", apiSock]), ...(reload ? ["--reload", ...reload.apiDirs.flatMap((d) => ["--reload-dir", d]), "--timeout-graceful-shutdown", "1"] : [])];
  const common = {
    ...baseEnv,
    ...PYTHON_ENV,
    PYTHONPATH: pythonPath,
    HF_HOME: path.join(modelsDir, "hf"),
    ...(token ? { ENGINE_TOKEN: token } : {}),
  };
  const engineFirst = isTcp(engineSock);
  return [
    ...(engineFirst ? [engineSpec({ python, sock: engineSock, pythonPath, flavor, dataDir, modelsDir, homeDir, token, baseEnv })] : []),
    {
      name: "api",
      cmd: python,
      args: apiArgs,
      ...(isTcp(apiSock) ? { endpoint: apiSock } : {}),
      ...(selfPicked(engineSock) ? { waitFor: "engine" } : {}),
      env: {
        ...common,
        ...(token ? { KOTOBA_API_TOKEN: token } : {}),
        // The scheme handler proxies with `Host: kotoba`.
        KOTOBA_ALLOWED_HOSTS: UPSTREAM_HOST,
        // The api's engine pool tells Kotoba's own processes (this app's
        // descendants) from other programs on the graphics card (host_load.py).
        KOTOBA_DESKTOP_PID: String(process.pid),
        // Nothing answers there yet when the window opens: "loading".
        ...(engineFirst ? {} : { KOTOBA_ENGINE_STARTS_LATER: "1" }),
        // Still being downloaded (apps/api/app/services/later_packages.py).
        ...(later ? { KOTOBA_SETUP_PENDING: "1", ...(later.sitePackages ? { KOTOBA_LATER_PACKAGES: later.sitePackages } : {}) } : {}),
        // The pool starts as this one socket; engines.js adds/removes more.
        // On Windows (TCP) the api just gets the engine's URL below.
        ...(isTcp(engineSock) ? {} : { ENGINE_UDS: engineSock, ENGINE_UDS_KOKORO: engineSock }),
        DATA_DIR: dataDir,
        MODELS_DIR: modelsDir,
        STATIC_DIR: staticDir,
        // Where api.log / engine.log go (GET /api/logs/location reports it).
        ...(logDir ? { KOTOBA_LOG_DIR: logDir } : {}),
        ...(appVersion ? { KOTOBA_APP_VERSION: appVersion } : {}),
        // Natively the api sees the real filesystem, so the "library must
        // be under HOST_HOME" rule (library_scan.py) is just "under $HOME".
        HOST_HOME: homeDir,
        // On Linux only the Host header: ENGINE_UDS routes the bytes to the
        // socket.
        // A function is evaluated at launch: by then the engine has reported
        // its self-picked port.
        ENGINE_URL_KOKORO: selfPicked(engineSock) ? () => tcpUrl(engineSock) : isTcp(engineSock) ? tcpUrl(engineSock) : `http://${UPSTREAM_HOST}`,
        NLTK_DATA: path.join(modelsDir, "nltk_data"),
        HF_HUB_OFFLINE: "1",
        KOTOBA_ENGINES: ["kokoro", ...Object.keys(modelSocks)].join(","),
        KOTOBA_DEVICE: DEVICE_ENV[flavor] ? "gpu" : "cpu",
        ...(cardLater ? { KOTOBA_CARD_LATER: "1" } : {}),
        ...Object.fromEntries(
          Object.entries(modelSocks).flatMap(([id, sock]) => [
            [`ENGINE_UDS_${id.toUpperCase()}`, sock],
            [`ENGINE_URL_${id.toUpperCase()}`, `http://${UPSTREAM_HOST}`],
          ]),
        ),
      },
    },
  ];
}

function createProcs({
  specs,
  venvDir,
  logDir,
  pidFile,
  spawn,
  platform = process.platform,
  kill = process.kill.bind(process),
  killTree = winKillTree,
  readCmdline = platform === "win32" ? winReadCmdline : defaultReadCmdline,
  isAlive = platform === "win32" ? winIsAlive : defaultIsAlive,
  healthGet = (sock) => getOverSocket(sock, "/api/health"),
  apiSock,
  engineSock,
  engineSocks = [engineSock],
  engineHealthGet = (sock) => getOverSocket(sock, "/health"),
  onCrash = /** @type {(name: string, codeOrSignal: any) => void} */ (() => {}),
  onExtraExit = /** @type {(name: string, codeOrSignal: any) => void} */ (() => {}),
  // Windows: asks the api to shut down cleanly (POST /api/shutdown), since
  // the only signal there is taskkill /F. Resolves { status } or rejects.
  requestApiShutdown = null,
  logMaxBytes = LOG_MAX_BYTES,
}) {
  const running = new Map(); // name -> { child, exited: Promise }
  const tails = new Map(); // name -> last LOG_LINES lines
  const stoppingExtras = new Set(); // extra engines being stopped on purpose
  const extraNames = new Set(); // engines started after launch (src/engines.js)
  const reported = new Map(); // name -> port it reported binding (LISTENING_RE)
  const portWaiters = new Map(); // name -> [resolve(port | null)]
  let stopping = false;
  const win = platform === "win32";

  // Signal `pid`'s whole process group (Linux: negative pid). Windows has
  // no groups or signals: any signal there is taskkill /T /F of its tree.
  // Throws if it's already gone.
  function signalGroup(pid, sig) {
    if (win) killTree(pid);
    else kill(-pid, sig);
  }

  function remember(name, line) {
    const buf = tails.get(name) || [];
    buf.push(line);
    if (buf.length > LOG_LINES) buf.shift();
    tails.set(name, buf);
  }

  function portReported(name, port) {
    reported.set(name, port);
    for (const resolve of portWaiters.get(name) || []) resolve(port);
    portWaiters.delete(name);
  }

  // The port `name` reported binding; null once it has exited without one,
  // or after `timeoutMs`.
  function waitPort(name, timeoutMs = PORT_WAIT_MS) {
    if (reported.has(name)) return Promise.resolve(reported.get(name));
    if (!running.has(name)) return Promise.resolve(null);
    return new Promise((resolve) => {
      const t = setTimeout(() => resolve(null), timeoutMs);
      t.unref?.();
      const list = portWaiters.get(name) || [];
      list.push((port) => {
        clearTimeout(t);
        resolve(port);
      });
      portWaiters.set(name, list);
    });
  }

  function writePids() {
    const pids = {};
    for (const [name, { child }] of running) pids[name] = child.pid;
    fs.mkdirSync(path.dirname(pidFile), { recursive: true });
    fs.writeFileSync(pidFile, JSON.stringify(pids));
  }

  // A previous run that died without stopping its children (kill -9,
  // a crash) leaves them running. Kill the ones recorded in the
  // pid file -- but only if the pid still runs our venv's python, since a
  // pid can have been reused by something unrelated since -- and wait
  // (up to `waitMs`) until they're gone, since SIGKILL is asynchronous and
  // the next start would otherwise race with them.
  async function killStale(waitMs = 15_000, pollMs = 100) {
    let pids = {};
    try {
      pids = JSON.parse(fs.readFileSync(pidFile, "utf8"));
    } catch {
      return 0;
    }
    const killed = [];
    for (const pid of Object.values(pids)) {
      const cmdline = readCmdline(pid);
      if (!cmdline || !cmdline.includes(venvDir)) continue;
      try {
        signalGroup(pid, "SIGKILL");
        killed.push(pid);
      } catch {
        // already gone
      }
    }
    fs.rmSync(pidFile, { force: true });
    const until = Date.now() + waitMs;
    while (killed.some(isAlive) && Date.now() < until) await sleep(pollMs);
    return killed.length;
  }

  function removeSockets() {
    for (const sock of [apiSock, ...engineSocks]) if (typeof sock === "string") fs.rmSync(sock, { force: true });
  }

  // Starts one process: its own process group (detached, so down() can
  // signal uvicorn and anything it spawned in one go via the negative pid),
  // its log file, and the crash report. On Windows `detached` would give it
  // a console window of its own instead, so it isn't detached there, and
  // windowsHide keeps python from flashing one up.
  function launch(spec) {
    tails.set(spec.name, []);
    reported.delete(spec.name);
    const logFile = path.join(logDir, `${spec.name}.log`);
    // Don't let a log-file error (disk full, dir removed) become an
    // uncaught exception in the main process.
    const openLog = () => {
      // Opened at once (not asynchronously by the stream), so the file is
      // there to be renamed however soon the next rotation comes.
      let fd = null;
      try {
        fd = fs.openSync(logFile, "w");
      } catch {
        // the stream reports it (below)
      }
      const stream = fd === null ? fs.createWriteStream(logFile, { flags: "w" }) : fs.createWriteStream(logFile, { fd });
      stream.on("error", (err) => console.error(`[kotoba] ${spec.name} log: ${err.message}`));
      return stream;
    };
    let logStream = openLog();
    let logBytes = 0;
    // Keeps the log under `logMaxBytes` (see LOG_MAX_BYTES). The open
    // stream finishes writing into the renamed file.
    const writeLog = (text) => {
      if (logStream.writableEnded) return;
      if (logBytes > 0 && logBytes + Buffer.byteLength(text) > logMaxBytes) {
        try {
          fs.renameSync(logFile, `${logFile}.1`);
          logStream.end();
          logStream = openLog();
          logBytes = 0;
          const note = `[kotoba] ${spec.name}.log reached ${Math.round(logMaxBytes / 1048576)} MB: the output before this is in ${spec.name}.log.1\n`;
          logStream.write(note);
          logBytes += Buffer.byteLength(note);
        } catch (err) {
          // Can't keep it small: stop writing rather than fill the disk.
          console.error(`[kotoba] ${spec.name} log: couldn't start a new one: ${err.message}`);
          logStream.end(`[kotoba] ${spec.name}.log reached its size limit; the output after this isn't kept\n`);
          return;
        }
      }
      logStream.write(text);
      logBytes += Buffer.byteLength(text);
    };
    // Function values are filled in now (a port another process reported).
    const env = Object.fromEntries(Object.entries(spec.env).map(([k, v]) => [k, typeof v === "function" ? v() : v]));
    const child = spawn(spec.cmd, spec.args, { env, detached: !win, windowsHide: true, stdio: ["ignore", "pipe", "pipe"] });
    // One partial-line buffer per stream, so a half line on stderr isn't
    // glued to the next chunk of stdout.
    const partials = { stdout: "", stderr: "" };
    const onData = (which) => (chunk) => {
      const text = chunk.toString();
      writeLog(text);
      const lines = (partials[which] + text).split(/\r?\n/);
      partials[which] = lines.pop();
      for (const line of lines) {
        remember(spec.name, line);
        const m = which === "stdout" && !reported.has(spec.name) ? LISTENING_RE.exec(line) : null;
        if (m) {
          const port = Number(m[1]);
          if (spec.endpoint && isTcp(spec.endpoint)) spec.endpoint.port = port;
          portReported(spec.name, port);
        }
      }
    };
    child.stdout.on("data", onData("stdout"));
    child.stderr.on("data", onData("stderr"));
    let logClosed = false;
    // Output can still arrive after "exit" (a crashing python's last
    // traceback), so the log ends on "close" (stdio drained), not "exit".
    const closeLog = () => {
      if (logClosed) return;
      logClosed = true;
      for (const which of ["stdout", "stderr"]) if (partials[which]) remember(spec.name, partials[which]);
      logStream.end();
    };
    const exited = new Promise((resolve) => {
      child.on("error", (err) => {
        remember(spec.name, String(err));
        closeLog();
        resolve(-1);
      });
      child.on("exit", (code, signal) => resolve(code ?? signal));
      child.on("close", closeLog);
    });
    exited.then((codeOrSignal) => {
      running.delete(spec.name);
      // Exited before reporting a port: nobody should wait for one.
      if (!reported.has(spec.name)) {
        for (const resolve of portWaiters.get(spec.name) || []) resolve(null);
        portWaiters.delete(spec.name);
      }
      if (extraNames.has(spec.name)) {
        // An engine started later: its exit is engines.js's business, never the
        // "Kotoba stopped unexpectedly" screen.
        const deliberate = stoppingExtras.delete(spec.name);
        extraNames.delete(spec.name);
        if (!stopping && !deliberate) onExtraExit(spec.name, codeOrSignal);
      } else if (!stopping) onCrash(spec.name, codeOrSignal);
    });
    running.set(spec.name, { child, exited, sock: spec.env?.ENGINE_UDS });
  }

  // Starts every spec in order. One with `waitFor` (Windows: the api) is
  // started only once that process has reported its port; without any,
  // everything is spawned before this returns (its promise resolves at
  // once). Resolves false if a `waitFor` never came (that process exited
  // or is too slow) or down() was called meanwhile: then the rest isn't
  // started, and waitHealthy() reports the failure.
  async function up() {
    stopping = false;
    // A stale socket file (previous run killed hard) would make bind fail.
    removeSockets();
    fs.mkdirSync(logDir, { recursive: true });
    for (const spec of specs) {
      if (spec.waitFor) {
        const port = await waitPort(spec.waitFor);
        if (stopping || port === null) return false;
      }
      launch(spec);
      writePids();
    }
    return true;
  }

  // Scaler API: start one more engine while the app runs. Throws once the
  // app is stopping, so a late spawn can't outlive down().
  function startExtra(spec) {
    if (stopping) throw new Error("stopping");
    if (spec.env.ENGINE_UDS) fs.rmSync(spec.env.ENGINE_UDS, { force: true });
    extraNames.add(spec.name);
    launch(spec);
    writePids();
  }

  function isRunning(name) {
    return running.has(name);
  }

  // For engines.js: stop one extra engine on purpose (SIGTERM to its group,
  // SIGKILL after `graceMs`), no crash report, and remove its socket file
  // (uvicorn leaves it behind). Resolves once it is gone.
  async function stopExtra(name, graceMs = 10_000, killMs = 5_000) {
    const entry = running.get(name);
    if (!entry) return;
    stoppingExtras.add(name);
    const signal = (sig) => {
      try {
        signalGroup(entry.child.pid, sig);
      } catch {
        // already gone
      }
    };
    const timeout = (ms) => new Promise((resolve) => setTimeout(() => resolve("timeout"), ms).unref?.());
    signal("SIGTERM");
    if ((await Promise.race([entry.exited, timeout(graceMs)])) === "timeout") {
      signal("SIGKILL");
      await Promise.race([entry.exited, timeout(killMs)]);
    }
    if (entry.sock) fs.rmSync(entry.sock, { force: true });
    stoppingExtras.delete(name);
    writePids();
  }

  // True once an extra engine answers /health on its socket; false on timeout
  // or as soon as it has exited.
  async function waitEngineHealthy(name, sock, timeoutMs, pollMs = 500) {
    const until = Date.now() + timeoutMs;
    while (true) {
      if (!running.has(name)) return false;
      try {
        const res = await engineHealthGet(sock);
        if (res.status === 200) return true;
      } catch {
        // not listening yet
      }
      if (Date.now() >= until) return false;
      await sleep(Math.min(pollMs, until - Date.now()));
    }
  }

  // True once the api answers /api/health; false on timeout or as soon as a
  // process up() started has exited (no point waiting out the timeout then).
  // That is the api, and on Windows the engine: nothing starts that one again.
  // It isn't waited for, only seen to be gone.
  async function waitHealthy(timeoutMs, pollMs = 15) {
    const until = Date.now() + timeoutMs;
    const allRun = () => specs.every((s) => running.has(s.name));
    while (true) {
      if (!allRun()) return false;
      try {
        const res = await healthGet(apiSock);
        if (res.status === 200) return allRun(); // one may have gone meanwhile
      } catch {
        // socket not there / not accepting connections yet
      }
      if (Date.now() >= until) return false;
      await sleep(Math.min(pollMs, until - Date.now()));
    }
  }

  // SIGTERM each process group, give them `graceMs` to exit, then SIGKILL.
  // After SIGKILL it waits at most `killMs` more: a process stuck in
  // uninterruptible sleep must not hang shutdown forever.
  async function down(graceMs = 10_000, killMs = 5_000) {
    stopping = true;
    const procs = [...running.values()];
    const signal = (sig) => {
      for (const { child } of procs) {
        try {
          signalGroup(child.pid, sig);
        } catch {
          // already gone
        }
      }
    };
    const timeout = (ms) => {
      let t;
      const promise = new Promise((resolve) => (t = setTimeout(() => resolve(true), ms)));
      return { promise, cancel: () => clearTimeout(t) };
    };
    // Windows: give the api its own clean exit first (lifespan shutdown:
    // exports left resumable, ffmpeg and workers stopped, db closed); the
    // taskkill below then only hits what is still running.
    const api = running.get("api");
    if (win && requestApiShutdown && api) {
      try {
        const res = await requestApiShutdown();
        if (res && res.status === 202) {
          const wait = timeout(graceMs);
          await Promise.race([api.exited, wait.promise]);
          wait.cancel();
        }
      } catch {
        // not answering: taskkill it like before
      }
    }
    signal("SIGTERM");
    const all = Promise.all(procs.map((p) => p.exited));
    const grace = timeout(graceMs);
    const timedOut = await Promise.race([all.then(() => false), grace.promise]);
    grace.cancel();
    if (timedOut) {
      signal("SIGKILL");
      const last = timeout(killMs);
      await Promise.race([all, last.promise]);
      last.cancel();
    }
    fs.rmSync(pidFile, { force: true });
    removeSockets();
  }

  // Last log lines of the processes started with up(), for the error screen's details.
  function logs() {
    return specs
      .map((s) => `--- ${s.name} ---\n${(tails.get(s.name) || []).join("\n")}`)
      .join("\n\n")
      .slice(-4000);
  }

  return { killStale, up, waitHealthy, down, logs, startExtra, stopExtra, isRunning, waitEngineHealthy, waitPort };
}

module.exports = { createProcs, processSpecs, engineSpec, defaultIsAlive, ROCM_ENV, CUDA_ENV, winReadCmdline, winKillTree };
