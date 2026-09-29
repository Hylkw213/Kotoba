"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { createStack } = require("../src/stack");

const PATHS = { dataDir: "/data-dir", modelsDir: "/models-dir", composeFile: "/res/compose.yml", rocmOverlay: "/res/compose.rocm.yml" };

// Records every run() call instead of executing anything, so these tests
// assert on exact argv/env/cwd without a docker binary anywhere in sight.
function recordingRun(response = { code: 0, out: "" }) {
  const calls = [];
  const fn = async (cmd, args, opts) => {
    calls.push({ cmd, args, opts });
    return response;
  };
  fn.calls = calls;
  return fn;
}

test("stack: prod/cpu -- up() uses -p kotoba-app, resources/compose.yml only, no rocm overlay", async () => {
  const run = recordingRun();
  const stack = createStack({
    docker: "docker",
    version: "1.2.3",
    flavor: "cpu",
    paths: PATHS,
    dev: false,
    repoDir: "/repo",
    run,
  });
  await stack.up();
  assert.equal(run.calls.length, 1);
  const { cmd, args, opts } = run.calls[0];
  assert.equal(cmd, "docker");
  assert.deepEqual(args, [
    "compose",
    "-p",
    "kotoba-app",
    "-f",
    "/res/compose.yml",
    "up",
    "-d",
    "--no-build",
    "api",
    "engine-kokoro",
  ]);
  assert.equal(opts.env.KOTOBA_VERSION, "1.2.3");
  assert.equal(opts.env.KOTOBA_FLAVOR, "cpu");
  assert.equal(opts.env.KOTOBA_DATA_DIR, "/data-dir");
  assert.equal(opts.env.KOTOBA_MODELS_DIR, "/models-dir");
  assert.ok(opts.env.KOTOBA_HOME); // os.homedir(), just needs to be set
  assert.equal(opts.env.VIDEO_GID, undefined);
  assert.equal(opts.env.RENDER_GID, undefined);
});

test("stack: prod/rocm -- adds -f compose.rocm.yml and VIDEO_GID/RENDER_GID", async () => {
  const run = recordingRun();
  const stack = createStack({
    docker: "docker",
    version: "1.2.3",
    flavor: "rocm",
    gpu: { videoGid: 44, renderGid: 989 },
    paths: PATHS,
    dev: false,
    repoDir: "/repo",
    run,
  });
  await stack.up();
  const { args, opts } = run.calls[0];
  assert.deepEqual(args.slice(0, 7), ["compose", "-p", "kotoba-app", "-f", "/res/compose.yml", "-f", "/res/compose.rocm.yml"]);
  assert.equal(opts.env.VIDEO_GID, "44");
  assert.equal(opts.env.RENDER_GID, "989");
});

test("stack: dev mode -- project kotoba-dev-app, no -f flags, cwd=repoDir, no extra env", async () => {
  const run = recordingRun();
  const stack = createStack({
    docker: "docker",
    flavor: "cpu",
    paths: PATHS,
    dev: true,
    repoDir: "/repo",
    run,
  });
  await stack.up();
  const { args, opts } = run.calls[0];
  assert.deepEqual(args, ["compose", "-p", "kotoba-dev-app", "up", "-d", "--no-build", "api", "engine-kokoro"]);
  assert.equal(opts.cwd, "/repo");
  assert.deepEqual(opts.env, {});
  // Dev mode must not invent KOTOBA_* compose vars -- the repo's own .env
  // and docker-compose.yml own that.
  assert.equal(opts.env.KOTOBA_VERSION, undefined);
});

test("stack: pull() and down() use the same compose args as up()", async () => {
  const run = recordingRun();
  const stack = createStack({ docker: "docker", flavor: "cpu", paths: PATHS, dev: false, version: "1.0.0", repoDir: "/repo", run });
  await stack.pull();
  await stack.down();
  assert.deepEqual(run.calls[0].args, ["compose", "-p", "kotoba-app", "-f", "/res/compose.yml", "pull", "api", "engine-kokoro"]);
  assert.deepEqual(run.calls[1].args, ["compose", "-p", "kotoba-app", "-f", "/res/compose.yml", "down"]);
});

test("stack: pull() filters progress lines and throws on failure", async () => {
  const runOk = async (cmd, args, opts) => {
    opts.onLine("abc123 Downloading [====>] 10MB/40MB");
    opts.onLine("abc123 Downloading [====>] 10MB/40MB"); // duplicate tick, should be deduped
    opts.onLine("abc123 Downloading [======>] 20MB/40MB");
    opts.onLine("");
    return { code: 0, out: "" };
  };
  const seen = [];
  const stack = createStack({ docker: "docker", flavor: "cpu", paths: PATHS, dev: false, version: "1.0.0", repoDir: "/repo", run: runOk });
  await stack.pull((line) => seen.push(line));
  assert.deepEqual(seen, ["abc123 Downloading [====>] 10MB/40MB", "abc123 Downloading [======>] 20MB/40MB"]);

  const runFail = async () => ({ code: 1, out: "network error" });
  const failingStack = createStack({ docker: "docker", flavor: "cpu", paths: PATHS, dev: false, version: "1.0.0", repoDir: "/repo", run: runFail });
  await assert.rejects(() => failingStack.pull());
});

test("stack: portInUse() -- our own running api container means false (reuse it)", async () => {
  const run = async (cmd, args) => {
    assert.ok(args.includes("ps"));
    return { code: 0, out: "api\trunning\n" };
  };
  const stack = createStack({
    docker: "docker",
    flavor: "cpu",
    paths: PATHS,
    dev: false,
    version: "1.0.0",
    repoDir: "/repo",
    run,
    probePort: async () => {
      throw new Error("should not probe the socket when our own container is running");
    },
  });
  assert.equal(await stack.portInUse(), false);
});

test("stack: portInUse() -- no container of ours, port free -> false", async () => {
  const run = async () => ({ code: 0, out: "" }); // `ps` with no match: empty stdout
  const stack = createStack({
    docker: "docker",
    flavor: "cpu",
    paths: PATHS,
    dev: false,
    version: "1.0.0",
    repoDir: "/repo",
    run,
    probePort: async () => false,
  });
  assert.equal(await stack.portInUse(), false);
});

test("stack: portInUse() -- no container of ours, port bound by something else -> true", async () => {
  const run = async () => ({ code: 0, out: "" });
  const stack = createStack({
    docker: "docker",
    flavor: "cpu",
    paths: PATHS,
    dev: false,
    version: "1.0.0",
    repoDir: "/repo",
    run,
    probePort: async () => true,
  });
  assert.equal(await stack.portInUse(), true);
});

test("stack: portInUse() -- our container exists but exited (not running) -> falls through to the port probe", async () => {
  const run = async () => ({ code: 0, out: "api\texited\n" });
  const stack = createStack({
    docker: "docker",
    flavor: "cpu",
    paths: PATHS,
    dev: false,
    version: "1.0.0",
    repoDir: "/repo",
    run,
    probePort: async () => false,
  });
  assert.equal(await stack.portInUse(), false);
});

test("stack: waitHealthy() -- resolves true as soon as fetch reports ok", async () => {
  const originalFetch = global.fetch;
  global.fetch = async () => ({ ok: true });
  try {
    const stack = createStack({ docker: "docker", flavor: "cpu", paths: PATHS, dev: false, version: "1.0.0", repoDir: "/repo", run: recordingRun() });
    assert.equal(await stack.waitHealthy(1000, 5), true);
  } finally {
    global.fetch = originalFetch;
  }
});

test("stack: waitHealthy() -- times out and resolves false when fetch never succeeds", async () => {
  const originalFetch = global.fetch;
  global.fetch = async () => {
    throw new Error("connection refused");
  };
  try {
    const stack = createStack({ docker: "docker", flavor: "cpu", paths: PATHS, dev: false, version: "1.0.0", repoDir: "/repo", run: recordingRun() });
    const start = Date.now();
    const ok = await stack.waitHealthy(30, 5);
    assert.equal(ok, false);
    assert.ok(Date.now() - start < 2000, "should not hang well past the timeout");
  } finally {
    global.fetch = originalFetch;
  }
});

test("stack: logs() returns the compose logs output, tail-limited, and never throws", async () => {
  const calls = [];
  const stack = createStack({
    docker: "docker",
    version: "0.1.0",
    flavor: "cpu",
    paths: { composeFile: "/r/compose.yml", rocmOverlay: "/r/compose.rocm.yml", dataDir: "/d", modelsDir: "/m" },
    dev: false,
    run: async (cmd, args) => {
      calls.push(args);
      return { code: 1, out: "api-1 | Traceback: boom" };
    },
  });
  const out = await stack.logs(20);
  assert.match(out, /boom/);
  assert.deepEqual(calls[0].slice(-4), ["logs", "--no-color", "--tail", "20"]);
});

function prodStackWith(run) {
  return createStack({
    docker: "docker",
    version: "0.1.0",
    flavor: "cpu",
    paths: { composeFile: "/r/compose.yml", rocmOverlay: "/r/compose.rocm.yml", dataDir: "/d", modelsDir: "/m" },
    dev: false,
    run,
  });
}

test("stack: imagesPresent() is true only when every listed image inspects", async () => {
  const have = new Set(["ghcr.io/hylkw213/kotoba-api:0.1.0", "ghcr.io/hylkw213/kotoba-kokoro:0.1.0-cpu"]);
  const run = async (cmd, args) => {
    if (args.includes("--images")) return { code: 0, out: [...have].join("\n") + "\n" };
    if (args[0] === "image" && args[1] === "inspect") return { code: have.has(args[2]) ? 0 : 1, out: "" };
    return { code: 1, out: "" };
  };
  assert.equal(await prodStackWith(run).imagesPresent(), true);

  const missing = async (cmd, args) => {
    if (args.includes("--images")) return { code: 0, out: "ghcr.io/hylkw213/kotoba-api:0.1.0\nghcr.io/hylkw213/kotoba-kokoro:0.1.0-cpu\n" };
    if (args[0] === "image") return { code: args[2].includes("kokoro") ? 1 : 0, out: "" };
    return { code: 1, out: "" };
  };
  assert.equal(await prodStackWith(missing).imagesPresent(), false);
});

test("stack: imagesPresent() is false when compose can't list images", async () => {
  assert.equal(await prodStackWith(async () => ({ code: 1, out: "boom" })).imagesPresent(), false);
});
