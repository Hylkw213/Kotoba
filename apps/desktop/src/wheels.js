// Resumable downloads for the runtime's few giant wheels (torch, triton,
// the nvidia-* libraries): several GB on the GPU flavors, and uv can't
// resume a wheel it was halfway through when the app closed -- it starts
// that file over. So src/runtime.js fetches these itself first, with HTTP
// Range requests into `<file>.part`, and hands uv the finished files as
// `name @ file:///... --hash=sha256:...` lines in a derived lock file. Every
// smaller package still comes from uv (its cache keeps whole wheels across
// an interrupted run, which is resume enough for a few MB each).
//
// Which file: the lock file pins every candidate wheel's sha256. The
// PyTorch index for the flavor (the same one uv's --torch-backend uses)
// lists files with `#sha256=` fragments, so the right wheel is the one
// whose hash is in the lock and whose tags fit this machine -- the very
// file uv would have picked. No hash match -> uv downloads it as before.
//
// No electron import; fetch and fs are injectable for node --test.
"use strict";

const crypto = require("node:crypto");
const fs = require("node:fs");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { Readable, Transform } = require("node:stream");
const { pipeline } = require("node:stream/promises");

const INDEX_BASE = "https://download.pytorch.org/whl";
// The packages worth a resumable download: the PyTorch index's own, which
// are also the only big ones (torch alone is 6 GB for ROCm).
const BIG_PACKAGE = /^(torch|triton|triton-rocm|pytorch-triton|pytorch-triton-rocm|nvidia-.+)$/;

// PEP 503 normalized name.
function normalizeName(name) {
  return name.toLowerCase().replace(/[-_.]+/g, "-");
}

// The `name==version \ --hash=sha256:... \ ...` blocks of a uv/pip-compile
// lock file: [{ name, version, hashes, start, end }], start/end being the
// block's line range [start, end) so it can be swapped out.
function parseLock(text) {
  const lines = text.split("\n");
  const entries = [];
  let cur = null;
  lines.forEach((line, i) => {
    const m = /^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s\\;]+)/.exec(line);
    if (m) {
      if (cur) entries.push(cur);
      cur = { name: normalizeName(m[1]), version: m[2], hashes: [], start: i, end: i + 1 };
    } else if (cur && /^\s+--hash=/.test(line) && cur.end === i) {
      cur.end = i + 1;
    }
    if (cur && cur.end === i + 1) {
      for (const h of line.matchAll(/--hash=sha256:([0-9a-f]{64})/g)) cur.hashes.push(h[1]);
    }
  });
  if (cur) entries.push(cur);
  return entries;
}

function bigEntries(lockText) {
  return parseLock(lockText).filter((e) => BIG_PACKAGE.test(e.name) && e.hashes.length);
}

// Does this wheel install on this machine? Only the shapes the PyTorch
// index uses: cp312/py3, and x86_64 Linux (glibc) or 64-bit Windows.
function wheelFits(filename, platform = process.platform) {
  const m = /^(.+)-([^-]+)-([^-]+)-([^-]+)\.whl$/.exec(filename);
  if (!m) return false;
  const [, , py, abi, plat] = m;
  const pyOk = py.split(".").some((t) => t === "cp312" || t === "py3" || t === "py312");
  const abiOk = abi.split(".").some((t) => t === "cp312" || t === "abi3" || t === "none");
  const platOk = plat
    .split(".")
    .some((t) => (platform === "win32" ? t === "win_amd64" : t === "any" || /^(manylinux\w*|linux)_x86_64$/.test(t)));
  return pyOk && abiOk && platOk;
}

// The `<a href="...#sha256=...">` links of a PEP 503 page: [{ url, filename, sha256 }].
function parseIndexPage(html, pageUrl) {
  const out = [];
  for (const m of html.matchAll(/href="([^"]+)"/g)) {
    const href = m[1].replace(/&amp;/g, "&");
    const hm = /#sha256=([0-9a-f]{64})$/.exec(href);
    if (!hm) continue;
    const url = new URL(href, pageUrl);
    url.hash = "";
    const filename = decodeURIComponent(url.pathname.split("/").pop());
    out.push({ url: url.toString(), filename, sha256: hm[1] });
  }
  return out;
}

// The file to download for one lock entry, or null (uv gets it then).
async function locate(entry, { backend, platform = process.platform, fetchImpl = fetch, signal }) {
  const pageUrl = `${INDEX_BASE}/${backend}/${entry.name}/`;
  const res = await fetchImpl(pageUrl, { signal });
  if (!res.ok) return null;
  const links = parseIndexPage(await res.text(), pageUrl);
  return links.find((l) => entry.hashes.includes(l.sha256) && wheelFits(l.filename, platform)) || null;
}

// The file's size: a 1-byte Range request (download-r2.pytorch.org answers
// HEAD too, but a ranged GET also proves resuming will work).
async function remoteSize(url, { fetchImpl = fetch, signal }) {
  const res = await fetchImpl(url, { headers: { Range: "bytes=0-0" }, signal });
  try {
    const range = res.headers.get("content-range");
    const m = range && /\/(\d+)$/.exec(range);
    if (m) return Number(m[1]);
    const len = res.headers.get("content-length");
    return res.ok && len ? Number(len) : null;
  } finally {
    await res.body?.cancel().catch(() => {});
  }
}

async function sha256File(file) {
  const h = crypto.createHash("sha256");
  await pipeline(fs.createReadStream(file), h);
  return h.digest("hex");
}

function partSize(part) {
  try {
    return fs.statSync(part).size;
  } catch {
    return 0;
  }
}

// Downloads `url` to `dest`, continuing `dest.part` if an earlier run left
// one, and checks the sha256 before renaming it into place (so `dest`
// existing means "complete and verified"). onBytes(done) reports progress.
// Network errors retry from where they stopped; `signal` aborts.
async function download({ url, dest, sha256, onBytes = /** @type {(done: number) => void} */ (() => {}), fetchImpl = fetch, signal, retries = 4, retryDelayMs = 2000 }) {
  if (fs.existsSync(dest)) return dest;
  const part = `${dest}.part`;
  fs.mkdirSync(path.dirname(dest), { recursive: true });
  for (let attempt = 0; ; attempt++) {
    let have = partSize(part);
    onBytes(have);
    try {
      const res = await fetchImpl(url, { headers: have ? { Range: `bytes=${have}-` } : {}, signal });
      if (res.status === 416) {
        // Nothing left to fetch: the part is whole (or wrong; the hash says).
        await res.body?.cancel().catch(() => {});
      } else if (res.status === 200 || res.status === 206) {
        if (res.status === 200) have = 0; // the server ignored Range: start over
        let done = have;
        const counter = new Transform({
          transform(chunk, _enc, cb) {
            done += chunk.length;
            onBytes(done);
            cb(null, chunk);
          },
        });
        await pipeline(Readable.fromWeb(res.body), counter, fs.createWriteStream(part, { flags: have ? "a" : "w" }), { signal });
      } else {
        await res.body?.cancel().catch(() => {});
        throw Object.assign(new Error(`HTTP ${res.status} for ${url}`), { fatal: res.status >= 400 && res.status < 500 });
      }
      if ((await sha256File(part)) !== sha256) {
        fs.rmSync(part, { force: true });
        throw new Error(`${path.basename(dest)} didn't match its checksum; it will be downloaded again`);
      }
      fs.renameSync(part, dest);
      return dest;
    } catch (err) {
      if (signal?.aborted || err.fatal || attempt >= retries) throw err;
      await new Promise((r) => setTimeout(r, retryDelayMs * (attempt + 1)));
    }
  }
}

// The derived lock file: `lockText` with each downloaded entry's block
// replaced by a direct, hashed reference to the local wheel.
function localLock(lockText, replaced) {
  const lines = lockText.split("\n");
  const byStart = new Map(replaced.map((r) => [r.entry.start, r]));
  const out = [];
  for (let i = 0; i < lines.length; i++) {
    const r = byStart.get(i);
    if (!r) {
      out.push(lines[i]);
      continue;
    }
    out.push(`${r.entry.name} @ ${pathToFileURL(r.file).href} --hash=sha256:${r.sha256}`);
    i = r.entry.end - 1;
  }
  return out.join("\n");
}

module.exports = {
  BIG_PACKAGE,
  INDEX_BASE,
  bigEntries,
  download,
  localLock,
  locate,
  normalizeName,
  parseIndexPage,
  parseLock,
  remoteSize,
  sha256File,
  wheelFits,
};
