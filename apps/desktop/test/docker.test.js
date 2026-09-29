"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const docker = require("../src/docker");

test("run: streams lines and captures combined output (real child process, not docker)", async () => {
  const lines = [];
  const result = await docker.run(process.execPath, ["-e", "console.log('one'); console.error('two')"], {
    onLine: (l) => lines.push(l),
  });
  assert.equal(result.code, 0);
  assert.deepEqual(lines.sort(), ["one", "two"]);
});

test("run: a nonexistent binary resolves (not rejects) with a nonzero code", async () => {
  const result = await docker.run(path.join(__dirname, "no-such-binary-xyz"), []);
  assert.equal(result.code, -1);
});

test("daemonStatus: exit 0 -> running", async () => {
  const status = await docker.daemonStatus("docker", async () => ({ code: 0, out: "" }));
  assert.equal(status, "running");
});

test("daemonStatus: permission-denied message -> no-permission", async () => {
  const status = await docker.daemonStatus("docker", async () => ({
    code: 1,
    out: "Got permission denied while trying to connect to the Docker daemon socket",
  }));
  assert.equal(status, "no-permission");
});

test("daemonStatus: connection-refused-style failure -> stopped", async () => {
  const status = await docker.daemonStatus("docker", async () => ({
    code: 1,
    out: "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. Is the docker daemon running?",
  }));
  assert.equal(status, "stopped");
});

test("startDaemon: pkexec succeeds -> true", async () => {
  const ok = await docker.startDaemon(async (cmd, args) => {
    assert.equal(cmd, "pkexec");
    assert.deepEqual(args, ["systemctl", "start", "docker"]);
    return { code: 0, out: "" };
  });
  assert.equal(ok, true);
});

test("startDaemon: missing pkexec or user cancel -> false", async () => {
  const missing = await docker.startDaemon(async () => ({ code: -1, out: "spawn pkexec ENOENT" }));
  const cancelled = await docker.startDaemon(async () => ({ code: 126, out: "" }));
  assert.equal(missing, false);
  assert.equal(cancelled, false);
});

test("composeAvailable: exit code decides true/false", async () => {
  assert.equal(await docker.composeAvailable("docker", async () => ({ code: 0, out: "" })), true);
  assert.equal(await docker.composeAvailable("docker", async () => ({ code: 1, out: "" })), false);
});

test("waitForDaemon: reports statuses and resolves true once running", async () => {
  const statuses = ["stopped", "stopped", "running"];
  const seen = [];
  const runFn = async () => ({ code: statuses.length ? 1 : 0, out: "" });
  let call = 0;
  const ok = await docker.waitForDaemon(
    "docker",
    5000,
    (s) => seen.push(s),
    async () => ({ code: statuses[call] === "running" ? 0 : 1, out: statuses[call++] === "no-permission" ? "permission denied" : "" }),
    5, // pollMs -- fast for the test
  );
  assert.equal(ok, true);
  assert.deepEqual(seen, ["stopped", "stopped", "running"]);
});

test("waitForDaemon: gives up and resolves false after the timeout", async () => {
  const ok = await docker.waitForDaemon("docker", 20, () => {}, async () => ({ code: 1, out: "" }), 5);
  assert.equal(ok, false);
});
