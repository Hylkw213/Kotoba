// Lifecycle of the two native processes the app runs while its window is
// open (ADR 0028; replaces the compose stack): the Kokoro engine on
// 127.0.0.1:8101 and the api (which also serves the web app) on
// 127.0.0.1:8000. Both are the runtime venv's python with Kotoba's source
// on PYTHONPATH. `spawn`, `kill`, `readCmdline` and `isAlive` are injected so tests
// never start a real process.
"use strict";

const fs = require("node:fs");
const net = require("node:net");
const path = require("node:path");

const API_PORT = 8000;
const ENGINE_PORT = 8101;
const HEALTH_URL = `http://127.0.0.1:${API_PORT}/api/health`;
const LOG_LINES = 200;

// Real "is 127.0.0.1:<port> bound" probe: try to listen on it ourselves.
// EADDRINUSE means yes; any other outcome means no.
function defaultProbePort(port) {
  return new Promise((resolve) => {
    const srv = net.createServer();
    srv.once("error", (err) => resolve(err.code === "EADDRINUSE"));
    srv.once("listening", () => srv.close(() => resolve(false)));
    srv.listen(port, "127.0.0.1");
  });
}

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

// The two process specs. `baseEnv` is the app's own environment, so
// things like HSA_OVERRIDE_GFX_VERSION or HF_TOKEN a user has set still
// reach the engine.
function processSpecs({ python, pythonPath, flavor, dataDir, modelsDir, staticDir, homeDir, token, baseEnv = {} }) {
  const common = {
    ...baseEnv,
    PYTHONPATH: pythonPath,
    PYTHONUNBUFFERED: "1",
    HF_HOME: path.join(modelsDir, "hf"),
    // Per-launch secret (ADR 0029): the api requires it from the app window,
    // the engine requires it from the api.
    ...(token ? { ENGINE_TOKEN: token } : {}),
  };
  return [
    {
      name: "engine",
      cmd: python,
      args: ["-m", "common.run"],
      env: {
        ...common,
        ENGINE_MODULE: "engine_kokoro.engine",
        ENGINE_PORT: String(ENGINE_PORT),
        ENGINE_HOST: "127.0.0.1",
        ...(flavor === "rocm" ? ROCM_ENV : { ENGINE_DEVICE: "cpu" }),
      },
    },
    {
      name: "api",
      cmd: python,
      args: ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", String(API_PORT)],
      env: {
        ...common,
        ...(token ? { KOTOBA_API_TOKEN: token } : {}),
        DATA_DIR: dataDir,
        MODELS_DIR: modelsDir,
        STATIC_DIR: staticDir,
        // Natively the api sees the real filesystem, so the "library must
        // be under HOST_HOME" rule (library_scan.py) is just "under $HOME".
        HOST_HOME: homeDir,
        ENGINE_URL_KOKORO: `http://127.0.0.1:${ENGINE_PORT}`,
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
  probePort = defaultProbePort,
  onCrash = () => {},
}) {
  const running = new Map(); // name -> { child, exited: Promise }
  const tails = new Map(); // name -> last LOG_LINES lines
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
  // a crash) leaves them holding the ports. Kill the ones recorded in the
  // pid file -- but only if the pid still runs our venv's python, since a
  // pid can have been reused by something unrelated since -- and wait
  // (up to `waitMs`) until they're gone, since SIGKILL is asynchronous and
  // the port check right after this would otherwise still see them.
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

  // Ports some *other* program holds (our own stale children are killed
  // by killStale() first).
  async function portsInUse() {
    const busy = [];
    for (const port of [API_PORT, ENGINE_PORT]) {
      if (await probePort(port)) busy.push(port);
    }
    return busy;
  }

  function up() {
    stopping = false;
    fs.mkdirSync(logDir, { recursive: true });
    for (const spec of specs) {
      tails.set(spec.name, []);
      const logStream = fs.createWriteStream(path.join(logDir, `${spec.name}.log`), { flags: "w" });
      // Own process group (detached), so down() can signal uvicorn and
      // anything it spawned in one go via the negative pid.
      const child = spawn(spec.cmd, spec.args, { env: spec.env, detached: true, stdio: ["ignore", "pipe", "pipe"] });
      let partial = "";
      const onData = (chunk) => {
        const text = chunk.toString();
        logStream.write(text);
        const lines = (partial + text).split(/\r?\n/);
        partial = lines.pop();
        for (const line of lines) remember(spec.name, line);
      };
      child.stdout.on("data", onData);
      child.stderr.on("data", onData);
      const exited = new Promise((resolve) => {
        child.on("error", (err) => {
          remember(spec.name, String(err));
          resolve(-1);
        });
        child.on("exit", (code, signal) => resolve(code ?? signal));
      });
      exited.then((codeOrSignal) => {
        if (partial) remember(spec.name, partial);
        logStream.end();
        running.delete(spec.name);
        if (!stopping) onCrash(spec.name, codeOrSignal);
      });
      running.set(spec.name, { child, exited });
    }
    writePids();
  }

  // True once the api answers /api/health; false on timeout or as soon
  // as either process has exited (no point waiting out the timeout then).
  async function waitHealthy(timeoutMs, pollMs = 500) {
    const until = Date.now() + timeoutMs;
    while (true) {
      if (running.size < specs.length) return false;
      try {
        const res = await fetch(HEALTH_URL);
        if (res.ok) return true;
      } catch {
        // not accepting connections yet
      }
      if (Date.now() >= until) return false;
      await sleep(Math.min(pollMs, until - Date.now()));
    }
  }

  // SIGTERM each process group, give them `graceMs` to exit, then SIGKILL.
  async function down(graceMs = 10_000) {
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
    signal("SIGTERM");
    const all = Promise.all(procs.map((p) => p.exited));
    const timedOut = await Promise.race([all.then(() => false), sleep(graceMs).then(() => true)]);
    if (timedOut) {
      signal("SIGKILL");
      await all;
    }
    fs.rmSync(pidFile, { force: true });
  }

  // Last log lines of both processes, for the error screen's details.
  function logs() {
    return specs
      .map((s) => `--- ${s.name} ---\n${(tails.get(s.name) || []).join("\n")}`)
      .join("\n\n")
      .slice(-4000);
  }

  return { killStale, portsInUse, up, waitHealthy, down, logs };
}

module.exports = { createProcs, processSpecs, API_PORT, ENGINE_PORT, ROCM_ENV };
