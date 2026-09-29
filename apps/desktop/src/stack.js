// Compose lifecycle for both the packaged app (prebuilt GHCR images,
// project "kotoba-app") and dev mode (the repo's own docker-compose.yml
// and locally-built images, project "kotoba-dev-app") -- see
// docs/desktop-app-plan.md's "Module contracts" for the full shape. All
// shell-outs go through the injected `run` (src/docker.js's run(), or a
// test double), so this file never touches a real docker daemon itself.
"use strict";

const os = require("node:os");
const net = require("node:net");

const PROD_PROJECT = "kotoba-app";
const DEV_PROJECT = "kotoba-dev-app";
const HEALTH_URL = "http://127.0.0.1:8000/api/health";
const SERVICES = ["api", "engine-kokoro"];

// Real "is 127.0.0.1:8000 bound" probe: try to listen on it ourselves.
// EADDRINUSE means yes; any other outcome means no. Injectable
// (createStack's `probePort`) so tests never open a real socket.
function defaultProbePort(port) {
  return new Promise((resolve) => {
    const srv = net.createServer();
    srv.once("error", (err) => resolve(err.code === "EADDRINUSE"));
    srv.once("listening", () => srv.close(() => resolve(false)));
    srv.listen(port, "127.0.0.1");
  });
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

// `docker compose pull` re-announces every layer on each percentage tick
// ("<layer id> Downloading [===>] 12MB/40MB"); keep only the latest line
// per (layer-id-or-line, verb) so progress reads as a handful of updating
// lines rather than a firehose from every layer of both images. Not
// trying to reconstruct a progress bar -- "a light filter is enough".
function makePullFilter(onProgress) {
  const last = new Map();
  return (line) => {
    const trimmed = line.trim();
    if (!trimmed) return;
    const m = trimmed.match(
      /^(\S+)\s+(Pulling|Waiting|Downloading|Verifying Checksum|Extracting|Download complete|Pull complete|Already exists)\b/,
    );
    const key = m ? m[1] : trimmed;
    if (last.get(key) === trimmed) return; // no change since last tick
    last.set(key, trimmed);
    onProgress(trimmed);
  };
}

function createStack({ docker, version, flavor, gpu = {}, paths, dev, repoDir, run, probePort = defaultProbePort }) {
  const project = dev ? DEV_PROJECT : PROD_PROJECT;

  // Dev mode deliberately passes no -f: compose only reads COMPOSE_FILE
  // from the repo's .env (written by scripts/detect-gpu.sh, which picks
  // compose.gpu.yml on a ROCm host) when no -f appears on the command
  // line at all. Passing -f docker-compose.yml here explicitly would make
  // compose ignore COMPOSE_FILE and silently lose the GPU overlay on a
  // ROCm dev machine.
  function composeArgs() {
    if (dev) return ["compose", "-p", project];
    const files = ["-f", paths.composeFile];
    if (flavor === "rocm") files.push("-f", paths.rocmOverlay);
    return ["compose", "-p", project, ...files];
  }

  function composeEnv() {
    // Dev: everything (GPU overlay, GIDs) comes from the repo's own .env.
    if (dev) return {};
    const env = {
      KOTOBA_VERSION: version,
      KOTOBA_FLAVOR: flavor,
      KOTOBA_DATA_DIR: paths.dataDir,
      KOTOBA_MODELS_DIR: paths.modelsDir,
      // Host $HOME for the library-import bind mount -- see
      // resources/compose.yml's comment on KOTOBA_HOME.
      KOTOBA_HOME: os.homedir(),
    };
    if (flavor === "rocm") {
      // compose.rocm.yml's group_add has its own fallback defaults, so
      // only set these when we actually detected them.
      if (gpu.videoGid != null) env.VIDEO_GID = String(gpu.videoGid);
      if (gpu.renderGid != null) env.RENDER_GID = String(gpu.renderGid);
    }
    return env;
  }

  // Dev mode needs cwd=repoDir so compose finds docker-compose.yml and
  // .env there with no -f given; prod mode's -f paths are absolute, so
  // the default cwd (the app's own) is fine.
  function cwd() {
    return dev ? repoDir : undefined;
  }

  async function runCompose(args, opts = {}) {
    const result = await run(docker, [...composeArgs(), ...args], {
      env: composeEnv(),
      cwd: cwd(),
      ...opts,
    });
    return result;
  }

  async function pull(onProgress) {
    const result = await runCompose(["pull", ...SERVICES], {
      onLine: onProgress ? makePullFilter(onProgress) : undefined,
    });
    if (result.code !== 0) {
      throw new Error(`docker compose pull failed (exit ${result.code}):\n${result.out.slice(-2000)}`);
    }
  }

  async function up() {
    const result = await runCompose(["up", "-d", "--no-build", ...SERVICES]);
    if (result.code !== 0) {
      throw new Error(`docker compose up failed (exit ${result.code}):\n${result.out.slice(-2000)}`);
    }
  }

  async function waitHealthy(timeoutMs, pollMs = 500) {
    const until = Date.now() + timeoutMs;
    while (true) {
      try {
        const res = await fetch(HEALTH_URL);
        if (res.ok) return true;
      } catch {
        // api container not accepting connections yet
      }
      if (Date.now() >= until) return false;
      await sleep(Math.min(pollMs, until - Date.now()));
    }
  }

  async function down() {
    const result = await runCompose(["down"]);
    if (result.code !== 0) {
      throw new Error(`docker compose down failed (exit ${result.code}):\n${result.out.slice(-2000)}`);
    }
  }

  // True when every image the stack needs is already in the local Docker
  // image store, so start-up can skip `pull`: an installed app then starts
  // offline, and a release whose images were built on this machine (never
  // pushed) still runs. A new app version names new tags, so it still
  // pulls the first time.
  async function imagesPresent() {
    const listed = await runCompose(["config", "--images", ...SERVICES]);
    if (listed.code !== 0) return false;
    const images = listed.out.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
    if (images.length === 0) return false;
    for (const image of images) {
      const inspected = await run(docker, ["image", "inspect", image], {});
      if (inspected.code !== 0) return false;
    }
    return true;
  }

  // Last lines of every service's log, for the error screen's "Show
  // details" when the stack came up but never got healthy. Never throws:
  // it only ever runs on a path that's already failing.
  async function logs(tail = 60) {
    const result = await runCompose(["logs", "--no-color", "--tail", String(tail)]);
    return result.out.slice(-4000);
  }

  // Distinguishes "our own stack already holds 8000" (a previous run's
  // containers survived a kill -9 -- fine, up() below reuses them) from
  // "something else has the port" (refuse to start, per the plan). We
  // trust `compose ps`'s state for the former rather than just probing
  // the socket, since a live TCP probe can't tell whose listener it is.
  async function portInUse() {
    const result = await runCompose(["ps", "--format", "{{.Service}}\t{{.State}}", "api"]);
    const line = result.code === 0 ? result.out.trim().split(/\r?\n/).find(Boolean) : null;
    const state = line ? line.split("\t")[1] : null;
    if (state && state.toLowerCase().startsWith("running")) return false;
    return probePort(8000);
  }

  return { pull, up, waitHealthy, down, portInUse, logs, imagesPresent };
}

module.exports = { createStack };
