"use strict";
const { test } = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const wheels = require("../src/wheels");

const H = (c) => c.repeat(64);

test("wheels: parseLock reads name, version, hashes and the block's lines", () => {
  const text = [
    "# header",
    "Foo_Bar==1.0 \\",
    `    --hash=sha256:${H("a")} \\`,
    `    --hash=sha256:${H("b")}`,
    "    # via x",
    `torch==2.14.1+rocm7.2 ; sys_platform == 'linux' --hash=sha256:${H("c")}`,
  ].join("\n");
  const [foo, torch] = wheels.parseLock(text);
  assert.deepEqual(foo, { name: "foo-bar", version: "1.0", hashes: [H("a"), H("b")], start: 1, end: 4 });
  assert.deepEqual(torch, { name: "torch", version: "2.14.1+rocm7.2", hashes: [H("c")], start: 5, end: 6 });
});

test("wheels: only the PyTorch index's giants get a resumable download", () => {
  const text = ["numpy==2 \\", `    --hash=sha256:${H("a")}`, "torch==2 \\", `    --hash=sha256:${H("b")}`, "triton-rocm==3 \\", `    --hash=sha256:${H("c")}`, "nvidia-cublas==13 \\", `    --hash=sha256:${H("d")}`, "torchvision==1"].join("\n");
  assert.deepEqual(wheels.bigEntries(text).map((e) => e.name), ["torch", "triton-rocm", "nvidia-cublas"]);
});

test("wheels: the real lock files resolve their giants", () => {
  const lock = (f) => fs.readFileSync(path.join(__dirname, "..", "runtime", `requirements-${f}.txt`), "utf8");
  assert.deepEqual(wheels.bigEntries(lock("rocm")).map((e) => e.name), ["torch", "triton-rocm"]);
  assert.deepEqual(wheels.bigEntries(lock("cpu")).map((e) => e.name), []);
  assert.deepEqual(wheels.bigEntries(lock("cpu-models")).map((e) => e.name), ["torch"]);
  assert.ok(wheels.bigEntries(lock("cuda")).length > 10);
});

test("wheels: wheelFits picks this machine's wheel", () => {
  const linux = (f) => wheels.wheelFits(f, "linux");
  const win = (f) => wheels.wheelFits(f, "win32");
  assert.ok(linux("torch-2.14.1+rocm7.2-cp312-cp312-manylinux_2_28_x86_64.whl"));
  assert.ok(linux("triton_rocm-3.8.0-cp312-cp312-linux_x86_64.whl"));
  assert.ok(linux("nvidia_cuda_nvrtc-13.0.88-py3-none-manylinux2010_x86_64.manylinux_2_12_x86_64.whl"));
  assert.ok(!linux("torch-2.14.1+cpu-cp311-cp311-manylinux_2_28_x86_64.whl"));
  assert.ok(!linux("torch-2.14.1+cpu-cp312-cp312-manylinux_2_28_aarch64.whl"));
  assert.ok(!linux("torch-2.14.1+cpu-cp312-cp312-win_amd64.whl"));
  assert.ok(win("torch-2.14.1+cpu-cp312-cp312-win_amd64.whl"));
  assert.ok(!win("torch-2.14.1+cpu-cp312-cp312-manylinux_2_28_x86_64.whl"));
  assert.ok(!linux("torch-2.14.1.tar.gz"));
});

test("wheels: parseIndexPage decodes file names and keeps the hash", () => {
  const html = `<a href="https://r2.example/whl/torch-2.14.1%2Brocm7.2-cp312-cp312-manylinux_2_28_x86_64.whl#sha256=${H("e")}" data-x="1">t</a><a href="/nohash.whl">n</a><a href="../rel/x-1-py3-none-any.whl#sha256=${H("f")}">r</a>`;
  const links = wheels.parseIndexPage(html, "https://download.pytorch.org/whl/rocm7.2/torch/");
  assert.deepEqual(links, [
    { url: "https://r2.example/whl/torch-2.14.1%2Brocm7.2-cp312-cp312-manylinux_2_28_x86_64.whl", filename: "torch-2.14.1+rocm7.2-cp312-cp312-manylinux_2_28_x86_64.whl", sha256: H("e") },
    { url: "https://download.pytorch.org/whl/rocm7.2/rel/x-1-py3-none-any.whl", filename: "x-1-py3-none-any.whl", sha256: H("f") },
  ]);
});

test("wheels: locate returns null without a hash match (uv's job then)", async () => {
  const fetchImpl = async () => new Response(`<a href="https://x/torch-1-cp312-cp312-linux_x86_64.whl#sha256=${H("9")}">t</a>`);
  assert.equal(await wheels.locate({ name: "torch", hashes: [H("1")] }, { backend: "cpu", platform: "linux", fetchImpl }), null);
});

test("wheels: localLock swaps only the downloaded blocks", () => {
  const text = ["a==1 \\", `    --hash=sha256:${H("a")}`, "torch==2 \\", `    --hash=sha256:${H("b")} \\`, `    --hash=sha256:${H("c")}`, "    # via a", "z==3"].join("\n");
  const [, torch] = wheels.parseLock(text);
  const out = wheels.localLock(text, [{ entry: torch, file: "/data/dl/torch 2.whl", sha256: H("c") }]);
  assert.equal(out, ["a==1 \\", `    --hash=sha256:${H("a")}`, `torch @ file:///data/dl/torch%202.whl --hash=sha256:${H("c")}`, "    # via a", "z==3"].join("\n"));
});

// download(): a little Range-capable server behind fetchImpl.
function server(body, { ignoreRange = false, failFirst = 0 } = {}) {
  const reqs = [];
  let fails = failFirst;
  const fetchImpl = async (_url, opts = {}) => {
    const range = opts.headers?.Range;
    reqs.push(range || null);
    if (fails-- > 0) throw new TypeError("fetch failed");
    const m = /bytes=(\d+)-/.exec(range || "");
    if (!m || ignoreRange) return new Response(body);
    if (+m[1] >= body.length) return new Response("", { status: 416 });
    return new Response(body.subarray(+m[1]), { status: 206 });
  };
  fetchImpl.reqs = reqs;
  return fetchImpl;
}
const BODY = Buffer.from("0123456789".repeat(100));
const SHA = crypto.createHash("sha256").update(BODY).digest("hex");
const tmp = () => fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-wheels-"));

test("wheels: download fetches, verifies and renames into place", async () => {
  const dest = path.join(tmp(), "w.whl");
  const bytes = [];
  await wheels.download({ url: "u", dest, sha256: SHA, fetchImpl: server(BODY), onBytes: (n) => bytes.push(n) });
  assert.deepEqual(fs.readFileSync(dest), BODY);
  assert.equal(fs.existsSync(`${dest}.part`), false);
  assert.equal(bytes.at(-1), BODY.length);
});

test("wheels: download continues a .part with a Range request", async () => {
  const dest = path.join(tmp(), "w.whl");
  fs.writeFileSync(`${dest}.part`, BODY.subarray(0, 300));
  const fetchImpl = server(BODY);
  await wheels.download({ url: "u", dest, sha256: SHA, fetchImpl });
  assert.deepEqual(fetchImpl.reqs, ["bytes=300-"]);
  assert.deepEqual(fs.readFileSync(dest), BODY);
});

test("wheels: a server that ignores Range gets the file from the start", async () => {
  const dest = path.join(tmp(), "w.whl");
  fs.writeFileSync(`${dest}.part`, BODY.subarray(0, 300));
  await wheels.download({ url: "u", dest, sha256: SHA, fetchImpl: server(BODY, { ignoreRange: true }) });
  assert.deepEqual(fs.readFileSync(dest), BODY);
});

test("wheels: a complete .part (416) is verified and kept", async () => {
  const dest = path.join(tmp(), "w.whl");
  fs.writeFileSync(`${dest}.part`, BODY);
  await wheels.download({ url: "u", dest, sha256: SHA, fetchImpl: server(BODY) });
  assert.deepEqual(fs.readFileSync(dest), BODY);
});

test("wheels: network errors retry and resume", async () => {
  const dest = path.join(tmp(), "w.whl");
  const fetchImpl = server(BODY, { failFirst: 2 });
  await wheels.download({ url: "u", dest, sha256: SHA, fetchImpl, retryDelayMs: 1 });
  assert.deepEqual(fs.readFileSync(dest), BODY);
});

test("wheels: a checksum mismatch throws and drops the bad .part", async () => {
  const dest = path.join(tmp(), "w.whl");
  await assert.rejects(wheels.download({ url: "u", dest, sha256: H("0"), fetchImpl: server(BODY), retries: 0 }), /checksum/);
  assert.equal(fs.existsSync(`${dest}.part`), false);
  assert.equal(fs.existsSync(dest), false);
});

test("wheels: an HTTP 404 isn't retried", async () => {
  const dest = path.join(tmp(), "w.whl");
  let n = 0;
  const fetchImpl = async () => (n++, new Response("no", { status: 404 }));
  await assert.rejects(wheels.download({ url: "u", dest, sha256: SHA, fetchImpl, retryDelayMs: 1 }), /HTTP 404/);
  assert.equal(n, 1);
});

test("wheels: an existing finished file isn't fetched again", async () => {
  const dest = path.join(tmp(), "w.whl");
  fs.writeFileSync(dest, BODY);
  const fetchImpl = server(BODY);
  await wheels.download({ url: "u", dest, sha256: SHA, fetchImpl });
  assert.deepEqual(fetchImpl.reqs, []);
});
