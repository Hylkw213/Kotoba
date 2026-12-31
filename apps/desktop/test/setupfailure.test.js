"use strict";
// Sorting and wording a failed runtime setup (#253), from uv outputs for
// each case (test/fixtures/uv-setup/, in uv's format) and Node's own errors.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const { classifySetupError, describeSetupFailure, errorLinesFirst } = require("../src/setupfailure");
const runtimeMod = require("../src/runtime");

const fixture = (name) => fs.readFileSync(path.join(__dirname, "fixtures", "uv-setup", name), "utf8");
// What runtime.js's step() throws for a failed uv run.
const uvFailure = (name) => new Error(`Installing Python packages failed (exit 2):\n${fixture(name)}`);

test("setup failure: each recorded uv output is sorted to its cause", () => {
  const cases = {
    "network-unreachable.txt": "network",
    "dns.txt": "network",
    "tls.txt": "tls",
    "disk-full.txt": "disk_full",
    "disk-full-windows.txt": "disk_full",
    "permission.txt": "permission",
    "hash-mismatch.txt": "other",
  };
  for (const [name, kind] of Object.entries(cases)) assert.equal(classifySetupError(uvFailure(name)), kind, name);
});

test("setup failure: Node's own errors (the resumable downloads) by their codes", () => {
  const fetchFailed = (code) => Object.assign(new TypeError("fetch failed"), { cause: Object.assign(new Error(`getaddrinfo ${code} download.pytorch.org`), { code }) });
  assert.equal(classifySetupError(fetchFailed("ENOTFOUND")), "network");
  assert.equal(classifySetupError(fetchFailed("EAI_AGAIN")), "network");
  assert.equal(classifySetupError(fetchFailed("ECONNREFUSED")), "network");
  assert.equal(classifySetupError(fetchFailed("ENETUNREACH")), "network");
  assert.equal(classifySetupError(Object.assign(new TypeError("fetch failed"), { cause: Object.assign(new Error("unable to get local issuer certificate"), { code: "UNABLE_TO_GET_ISSUER_CERT_LOCALLY" }) })), "tls");
  assert.equal(classifySetupError(Object.assign(new Error("ENOSPC: no space left on device, write"), { code: "ENOSPC" })), "disk_full");
  assert.equal(classifySetupError(Object.assign(new Error("EACCES: permission denied, mkdir '/x'"), { code: "EACCES" })), "permission");
  assert.equal(classifySetupError(new Error("The installed Python environment doesn't work:\nImportError: libfoo.so")), "other");
  assert.equal(classifySetupError("weird"), "other");
  assert.equal(classifySetupError(new Error("huggingface_hub.errors.LocalEntryNotFoundError: An error happened while trying to locate the file on the Hub")), "network");
});

test("setup failure: the headline and advice name the cause and what to do", () => {
  const net = describeSetupFailure(uvFailure("network-unreachable.txt"));
  assert.equal(net.title, "No internet connection");
  assert.match(net.advice, /Retry when you're back online/);
  assert.match(net.advice, /already downloaded is kept/);

  const full = describeSetupFailure(uvFailure("disk-full.txt"), { dir: "/home/u/.local/share/kotoba/runtime", needBytes: 9.5e9 });
  assert.equal(full.title, "The disk is full");
  assert.equal(full.advice, "Kotoba needs about 9.5 GB free in /home/u/.local/share/kotoba/runtime for setup. Free up space, then Retry: what's already downloaded is kept.");
  assert.doesNotMatch(full.advice, /continues from where it stopped/); // Retry alone can't help

  assert.equal(describeSetupFailure(uvFailure("tls.txt")).title, "Couldn't make a secure connection");
  assert.match(describeSetupFailure(uvFailure("permission.txt"), { dir: "/r" }).advice, /Permission was denied in \/r/);

  const other = describeSetupFailure(uvFailure("hash-mismatch.txt"));
  assert.equal(other.title, "Setup couldn't finish");
  assert.equal(other.advice, "What's already downloaded is kept, so Retry continues from where it stopped.");
});

test("setup failure: the details put uv's error lines before the download list", () => {
  const { details } = describeSetupFailure(uvFailure("network-unreachable.txt"));
  const lines = details.split("\n");
  assert.match(lines[0], /failed \(exit 2\)/);
  assert.match(lines[1], /^error: Failed to fetch/);
  assert.ok(lines.findIndex((l) => /os error 101/.test(l)) < lines.findIndex((l) => /^Downloading/.test(l)));
  // nothing is lost
  for (const line of fixture("network-unreachable.txt").split("\n").filter(Boolean)) assert.ok(details.includes(line), line);
  // text without error lines is left alone
  assert.equal(errorLinesFirst("a\nb"), "a\nb");
});

test("setup: too little free space stops before anything is downloaded, and says how much", async () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-space-test-"));
  const lockDir = path.join(root, "locks");
  fs.mkdirSync(lockDir);
  fs.writeFileSync(path.join(lockDir, "requirements-rocm.txt"), "torch==2.14.1+rocm7.2\n");
  fs.writeFileSync(path.join(lockDir, "requirements-nodeps.txt"), "kokoro==0.9.4\n");
  const baseDir = path.join(root, "runtime");
  const calls = [];
  const fetched = [];
  const fiveGb = () => ({ bavail: 5e9 / 4096, bsize: 4096 });
  const rt = runtimeMod.createRuntime({
    baseDir, flavor: "rocm", lockDir, uv: "uv", platform: "linux", statfs: fiveGb, log: () => {},
    run: async (cmd, args) => (calls.push(args), { code: 0, out: "" }),
    fetchImpl: async (url) => (fetched.push(url), new Response("", { status: 404 })),
  });
  const err = await rt.install().then(() => null, (e) => e);
  assert.ok(err, "install should fail");
  assert.equal(err.code, "KOTOBA_NO_SPACE");
  assert.equal(calls.length + fetched.length, 0, "nothing downloaded or run");
  const d = describeSetupFailure(err);
  assert.equal(d.kind, "no_space");
  assert.equal(d.title, "Not enough free space");
  assert.equal(d.advice, `Kotoba needs about 9.5 GB for setup in ${baseDir}; that disk has 5.0 GB free. Free up space, then Retry.`);
});

test("setup: the space check counts what an interrupted setup already put there, and an unreadable disk isn't checked", () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-space-test-"));
  fs.mkdirSync(path.join(root, "downloads"), { recursive: true });
  fs.writeFileSync(path.join(root, "downloads", "torch.whl.part"), Buffer.alloc(3000));
  assert.equal(runtimeMod.dirBytes(path.join(root, "downloads")), 3000);
  assert.equal(runtimeMod.dirBytes(path.join(root, "missing")), 0);
  const disk = (free) => () => ({ bavail: free, bsize: 1 });
  const need = 1e9;
  // 1 GB needed, 0.9 GB already there: 0.1 GB + the margin
  const ok = runtimeMod.checkSpace({ baseDir: root, needBytes: need, already: 0.9e9, statfs: disk(0.61e9) });
  assert.equal(ok.needBytes, 0.1e9 + runtimeMod.SPACE_MARGIN);
  assert.throws(() => runtimeMod.checkSpace({ baseDir: root, needBytes: need, statfs: disk(1e9) }), { code: "KOTOBA_NO_SPACE" });
  assert.equal(runtimeMod.checkSpace({ baseDir: root, needBytes: need, statfs: () => { throw Object.assign(new Error("x"), { code: "ENOSYS" }); } }).freeBytes, null);
  // a runtime folder that doesn't exist yet: its parent's disk
  const seen = [];
  runtimeMod.freeBytes(path.join(root, "not", "yet"), (d) => {
    seen.push(d);
    if (d !== root) throw Object.assign(new Error("nope"), { code: "ENOENT" });
    return { bavail: 1, bsize: 1 };
  });
  assert.deepEqual(seen, [path.join(root, "not", "yet"), path.join(root, "not"), root]);
});

test("setup: each flavor knows roughly what it needs (ROCm about 9 GB)", () => {
  assert.equal(runtimeMod.SETUP_BYTES.rocm, 9e9);
  assert.ok(runtimeMod.SETUP_BYTES.cpu < runtimeMod.SETUP_BYTES.cuda);
});

test("setup failure screen: headline, advice and details for fail(), both apart and as one detail", () => {
  const { setupFailScreen } = require("../src/setupfailure");
  const s = setupFailScreen(uvFailure("disk-full.txt"), { dir: "/rt", needBytes: 2e9 });
  assert.equal(s.text, "The disk is full");
  assert.equal(s.advice, "Kotoba needs about 2.0 GB free in /rt for setup. Free up space, then Retry: what's already downloaded is kept.");
  assert.match(s.details, /^Installing Python packages failed \(exit 2\):\nerror: Failed to install/);
  // the one-string form splits back into the same two at the first blank line
  const cut = s.detail.indexOf("\n\n");
  assert.equal(s.detail.slice(0, cut), s.advice);
  assert.equal(s.detail.slice(cut + 2), s.details);
  assert.ok(s.advice.length <= 300 && !s.advice.includes("\n"), "short enough to be shown as the lead");
  // no runtime need known (only the models were missing): no number
  assert.equal(setupFailScreen(uvFailure("disk-full.txt"), { dir: "/rt" }).advice, "There's no free space left in /rt. Free up space, then Retry: what's already downloaded is kept.");
});

test("setupfailure: ONNX Runtime's graphics card warning isn't taken for the cause", () => {
  const warning =
    '2026-12-31 09:29:19.34 [W:onnxruntime:Default, device_discovery.cc:484 DiscoverDevicesForPlatform] GPU device discovery failed: message: Permission denied, filesystem path: "/sys/bus/pci/devices"';
  const failed = (cause) => new Error(`Downloading the text-processing models failed (exit 1):\n${warning}\n${cause}`);
  assert.equal(classifySetupError(failed("ValueError: Error loading punkt_tab")), "other");
  assert.equal(classifySetupError(failed("[Errno 111] Connection refused")), "network");
  assert.equal(classifySetupError(failed("PermissionError: [Errno 13] Permission denied: '/x'")), "permission");
});
