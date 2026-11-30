// Lifecycle of the two native processes the app runs while its window is
// open (ADR 0028; replaces the compose stack): the Kokoro engine and the
// api, each listening on a unix socket, not a TCP port (ADR 0030). The
// window reaches the api through the kotoba:// scheme handler
// (src/scheme.js). Both are the runtime venv's python with Kotoba's source
// on PYTHONPATH. `spawn`, `kill`, `readCmdline`, `isAlive` and `healthGet`
// are injected so tests never start a real process.
"use strict";

const fs = require("node:fs");
const path = require("node:path");

const { getOverSocket, UPSTREAM_HOST } = require("./scheme");

const LOG_LINES = 200;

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

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// ROCm settings carried over from compose.gpu.yml's engine-kokoro block;
// the container-only parts (devices, group_add, seccomp, ipc, shm_size)
// have no native equivalent and aren't needed. "cuda" is how ROCm torch
// names the GPU device.
const ROCM_ENV = {
  ENGINE_DEVICE: "cuda",
  MIOPEN_FIND_MODE: "FAST",
  TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL: "1",
  ROCBLAS_USE_HIPBLASLT: "0",
};

// The engine process spec for one socket. The first engine is "engine"; the
// scaler's extra ones (src/scaler.js) are "engine-2", "engine-3", ...
function engineSpec({ python, sock, name = "engine", pythonPath, flavor, dataDir, modelsDir, homeDir, token, baseEnv = {} }) {
  return {
    name,
    cmd: python,
    args: ["-m", "common.run"],
    env: {
      ...baseEnv,
      PYTHONPATH: pythonPath,
      HF_HOME: path.join(modelsDir, "hf"),
      // Same token as the api's: the api sends it with every engine request,
      // the engine requires it from the api.
      ...(token ? { ENGINE_TOKEN: token } : {}),
      ENGINE_MODULE: "engine_kokoro.engine",
      ENGINE_UDS: sock,
      // The api's engine client sends `Host: kotoba` (see ENGINE_URL_KOKORO).
      ENGINE_ALLOWED_HOSTS: UPSTREAM_HOST,
      ...(flavor === "rocm" ? ROCM_ENV : { ENGINE_DEVICE: "cpu" }),
    },
  };
}

// The two process specs at launch: ONE engine and the api. `baseEnv` is the
// app's own environment, so things like HSA_OVERRIDE_GFX_VERSION or HF_TOKEN
// a user has set still reach the engine. `reload` (dev mode only) is
// `{ apiDirs }`: the api then runs under `uvicorn --reload` watching those
// directories (the engine isn't reloaded: that would drop its loaded model).
// A reload also passes `--timeout-graceful-shutdown 1`, since the window's
// endless SSE stream would otherwise block the api restart forever.
//
// More engines (one per book prepared at once, GPU flavor only) are started
// and stopped while the app runs by the scaler (src/scaler.js); the api
// learns each change through `PUT /api/engines/kokoro/pool`.
function processSpecs({ python, apiSock, engineSock, pythonPath, flavor, dataDir, modelsDir, staticDir, homeDir, token, baseEnv = {}, reload = null, logDir = null, appVersion = null }) {
  const common = {
    ...baseEnv,
    PYTHONPATH: pythonPath,
    HF_HOME: path.join(modelsDir, "hf"),
    ...(token ? { ENGINE_TOKEN: token } : {}),
  };
  return [
    engineSpec({ python, sock: engineSock, pythonPath, flavor, dataDir, modelsDir, homeDir, token, baseEnv }),
    {
      name: "api",
      cmd: python,
      args: ["-m", "uvicorn", "app.main:app", "--uds", apiSock, ...(reload ? ["--reload", ...reload.apiDirs.flatMap((d) => ["--reload-dir", d]), "--timeout-graceful-shutdown", "1"] : [])],
      env: {
        ...common,
        ...(token ? { KOTOBA_API_TOKEN: token } : {}),
        // The scheme handler proxies with `Host: kotoba`.
        KOTOBA_ALLOWED_HOSTS: UPSTREAM_HOST,
        ENGINE_UDS: engineSock,
        // The pool starts as this one socket; the scaler adds/removes more.
        ENGINE_UDS_KOKORO: engineSock,
        DATA_DIR: dataDir,
        MODELS_DIR: modelsDir,
        STATIC_DIR: staticDir,
        // Where api.log / engine.log go (GET /api/logs/location reports it).
        ...(logDir ? { KOTOBA_LOG_DIR: logDir } : {}),
        ...(appVersion ? { KOTOBA_APP_VERSION: appVersion } : {}),
        // Natively the api sees the real filesystem, so the "library must
        // be under HOST_HOME" rule (library_scan.py) is just "under $HOME".
        HOST_HOME: homeDir,
        // Only the Host header: ENGINE_UDS routes the bytes to the socket.
        ENGINE_URL_KOKORO: `http://${UPSTREAM_HOST}`,
        NLTK_DATA: path.join(modelsDir, "nltk_data"),
        HF_HUB_OFFLINE: "1",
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
  kill = process.kill.bind(process),
  readCmdline = defaultReadCmdline,
  isAlive = defaultIsAlive,
  healthGet = (sock) => getOverSocket(sock, "/api/health"),
  apiSock,
  engineSock,
  engineSocks = [engineSock],
  engineHealthGet = (sock) => getOverSocket(sock, "/health"),
  onCrash = () => {},
  onExtraExit = () => {},
}) {
  const running = new Map(); // name -> { child, exited: Promise }
  const tails = new Map(); // name -> last LOG_LINES lines
  const stoppingExtras = new Set(); // extra engines being stopped on purpose
  const extraNames = new Set(); // engines started after launch (src/scaler.js)
  let stopping = false;

  function remember(name, line) {
    const buf = tails.get(name) || [];
    buf.push(line);
    if (buf.length > LOG_LINES) buf.shift();
    tails.set(name, buf);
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
        kill(-pid, "SIGKILL");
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
    for (const sock of [apiSock, ...engineSocks]) if (sock) fs.rmSync(sock, { force: true });
  }

  // Starts one process: its own process group (detached, so down() can
  // signal uvicorn and anything it spawned in one go via the negative pid),
  // its log file, and the crash report.
  function launch(spec) {
    tails.set(spec.name, []);
    const logStream = fs.createWriteStream(path.join(logDir, `${spec.name}.log`), { flags: "w" });
    const child = spawn(spec.cmd, spec.args, { env: spec.env, detached: true, stdio: ["ignore", "pipe", "pipe"] });
    // Don't let a log-file error (disk full, dir removed) become an
    // uncaught exception in the main process.
    logStream.on("error", (err) => console.error(`[kotoba] ${spec.name} log: ${err.message}`));
    // One partial-line buffer per stream, so a half line on stderr isn't
    // glued to the next chunk of stdout.
    const partials = { stdout: "", stderr: "" };
    const onData = (which) => (chunk) => {
      const text = chunk.toString();
      if (!logStream.writableEnded) logStream.write(text);
      const lines = (partials[which] + text).split(/\r?\n/);
      partials[which] = lines.pop();
      for (const line of lines) remember(spec.name, line);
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
      if (extraNames.has(spec.name)) {
        // A scaled engine: its exit is the scaler's business, never the
        // "Kotoba stopped unexpectedly" screen.
        const deliberate = stoppingExtras.delete(spec.name);
        extraNames.delete(spec.name);
        if (!stopping && !deliberate) onExtraExit(spec.name, codeOrSignal);
      } else if (!stopping) onCrash(spec.name, codeOrSignal);
    });
    running.set(spec.name, { child, exited });
  }

  function up() {
    stopping = false;
    // A stale socket file (previous run killed hard) would make bind fail.
    removeSockets();
    fs.mkdirSync(logDir, { recursive: true });
    for (const spec of specs) launch(spec);
    writePids();
  }

  // Scaler API: start one more engine while the app runs. Throws once the
  // app is stopping, so a late spawn can't outlive down().
  function startExtra(spec) {
    if (stopping) throw new Error("stopping");
    fs.rmSync(spec.env.ENGINE_UDS, { force: true });
    extraNames.add(spec.name);
    launch(spec);
    writePids();
  }

  function isRunning(name) {
    return running.has(name);
  }

  // Scaler API: stop one extra engine on purpose (SIGTERM to its group,
  // SIGKILL after `graceMs`), no crash report. Resolves once it is gone.
  async function stopExtra(name, graceMs = 10_000, killMs = 5_000) {
    const entry = running.get(name);
    if (!entry) return;
    stoppingExtras.add(name);
    const signal = (sig) => {
      try {
        kill(-entry.child.pid, sig);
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

  // True once the api answers /api/health; false on timeout or as soon
  // as either process has exited (no point waiting out the timeout then).
  async function waitHealthy(timeoutMs, pollMs = 500) {
    const until = Date.now() + timeoutMs;
    while (true) {
      if (running.size < specs.length) return false;
      try {
        const res = await healthGet(apiSock);
        if (res.status === 200) return true;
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
          kill(-child.pid, sig);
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

  // Last log lines of both processes, for the error screen's details.
  function logs() {
    return specs
      .map((s) => `--- ${s.name} ---\n${(tails.get(s.name) || []).join("\n")}`)
      .join("\n\n")
      .slice(-4000);
  }

  return { killStale, up, waitHealthy, down, logs, startExtra, stopExtra, isRunning, waitEngineHealthy };
}

module.exports = { createProcs, processSpecs, engineSpec, ROCM_ENV };
