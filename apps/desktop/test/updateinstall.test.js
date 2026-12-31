"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { createInstaller, installKind, parseManifest, downloadBase } = require("../src/updateinstall");
const { createUpdates } = require("../src/updates");

// release.json as #318 writes it; every file's content is PAYLOAD.
const MANIFEST = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/release/release.json"), "utf8"));
const PAYLOAD = Buffer.from("new version");
const BASE = downloadBase("1.2.0");

function tmp() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "kotoba-updateinstall-"));
}

// A fake GitHub: release.json for 1.2.0, and the files in pieces.
function github({ manifest = MANIFEST, body = PAYLOAD, manifestStatus = 200 } = {}) {
  const g = { requests: [] };
  g.fetch = async (url, opts) => {
    g.requests.push({ url, opts });
    if (url === `${BASE}/release.json`) {
      if (manifestStatus !== 200) return { ok: false, status: manifestStatus };
      return { ok: true, status: 200, json: async () => manifest };
    }
    if (url.startsWith(`${BASE}/`)) {
      const pieces = [body.subarray(0, 4), body.subarray(4)];
      return {
        ok: true,
        status: 200,
        body: (async function* () {
          for (const p of pieces) yield new Uint8Array(p);
        })(),
      };
    }
    return { ok: false, status: 404 };
  };
  return g;
}

function appImage() {
  const dir = tmp();
  const file = path.join(dir, "Kotoba.AppImage");
  fs.writeFileSync(file, "old version");
  fs.chmodSync(file, 0o755);
  return { dir, file };
}

test("install kind: AppImage, NSIS, AUR, deb, pacman, tar.gz, dev", () => {
  const fakeFs = (files = [], dirs = {}) => ({
    existsSync: (p) => files.includes(p),
    readFileSync: (p) => {
      if (files.includes(p)) return "aur\n";
      throw new Error("ENOENT");
    },
    readdirSync: (p) => {
      if (dirs[p]) return dirs[p];
      throw new Error("ENOENT");
    },
  });
  const linux = { platform: "linux", env: {}, resourcesPath: "/opt/Kotoba/resources" };
  const mounted = { APPIMAGE: "/home/u/Kotoba.AppImage", APPDIR: "/tmp/.mount_Kotoba" };
  assert.equal(installKind({ ...linux, env: mounted, execPath: "/tmp/.mount_Kotoba/kotoba-audiobooks", fs: fakeFs() }), "appimage");
  // Opened from another AppImage (a terminal, an editor): those are its
  // variables, and it must never be replaced with Kotoba.
  const other = { env: { APPIMAGE: "/home/u/Editor.AppImage", APPDIR: "/tmp/.mount_Editor" }, execPath: "/opt/Kotoba/kotoba-audiobooks" };
  assert.equal(installKind({ ...linux, ...other, fs: fakeFs(["/opt/Kotoba/resources/package-type"]) }), "aur");
  assert.equal(installKind({ ...linux, ...other, fs: fakeFs() }), "tar.gz");
  assert.equal(installKind({ ...linux, ...other, env: { APPIMAGE: "/home/u/Editor.AppImage" }, fs: fakeFs() }), "tar.gz");
  assert.equal(installKind({ ...linux, fs: fakeFs(["/opt/Kotoba/resources/package-type"]) }), "aur");
  assert.equal(installKind({ ...linux, fs: fakeFs(["/var/lib/dpkg/info/kotoba-audiobooks.list"]) }), "deb");
  assert.equal(installKind({ ...linux, fs: fakeFs([], { "/var/lib/pacman/local": ["glibc-2.40-1", "kotoba-audiobooks-1.2.0-1"] }) }), "pacman");
  assert.equal(installKind({ ...linux, fs: fakeFs([], { "/var/lib/pacman/local": ["glibc-2.40-1"] }) }), "tar.gz");
  assert.equal(installKind({ ...linux, isPackaged: false, env: { APPIMAGE: "/x" }, fs: fakeFs() }), null);
  const exe = path.join("C:", "Users", "u", "AppData", "Local", "Programs", "Kotoba", "Kotoba.exe");
  const uninstaller = path.join(path.dirname(exe), "Uninstall Kotoba.exe");
  assert.equal(installKind({ platform: "win32", execPath: exe, fs: fakeFs([uninstaller]) }), "nsis");
  assert.equal(installKind({ platform: "win32", execPath: exe, fs: fakeFs() }), "tar.gz");
  assert.equal(installKind({ platform: "darwin", fs: fakeFs() }), null);
});

test("release.json: only for its own version, with plain names and real hashes", () => {
  const m = parseManifest(MANIFEST, "1.2.0");
  assert.equal(m.schema, 44);
  assert.deepEqual(
    m.files.map((f) => f.kind),
    ["appimage", "nsis", "deb", "pacman", "tar.gz"],
  );
  assert.equal(parseManifest(MANIFEST, "1.1.0"), null);
  const withFile = (f) => ({ ...MANIFEST, files: [{ ...MANIFEST.files[0], ...f }] });
  assert.equal(parseManifest(withFile({ name: "../../.bashrc" }), "1.2.0"), null);
  assert.equal(parseManifest(withFile({ name: "a/b.AppImage" }), "1.2.0"), null);
  assert.equal(parseManifest(withFile({ sha256: "abc" }), "1.2.0"), null);
  assert.equal(parseManifest(withFile({ size: -1 }), "1.2.0"), null);
  // A kind this version doesn't know is skipped, not an error.
  assert.deepEqual(parseManifest(withFile({ kind: "flatpak" }), "1.2.0").files, []);
  assert.equal(parseManifest(null, "1.2.0"), null);
});

test("no request without a click: creating, checking state, and the update checker", async () => {
  const g = github();
  const { file } = appImage();
  const inst = createInstaller({ fetch: g.fetch, kind: "appimage", appImagePath: file, tempDir: tmp() });
  inst.state();
  inst.cancel();
  assert.equal(inst.runInstaller({ restart: true }), false);
  const updates = createUpdates({
    fetch: g.fetch,
    readSettings: () => ({}),
    writeSettings: () => {},
    currentVersion: "1.1.0",
    installer: inst,
  });
  updates.start();
  assert.equal(updates.state().install.phase, "idle");
  assert.equal(updates.state().install.self, true);
  updates.stop();
  assert.equal(g.requests.length, 0);
});

test("a package-manager install can't install, and asks nothing", async () => {
  for (const kind of ["deb", "pacman", "tar.gz", "aur", null]) {
    const g = github();
    const inst = createInstaller({ fetch: g.fetch, kind, tempDir: tmp() });
    assert.equal(inst.state().self, false);
    await assert.rejects(inst.install("1.2.0"));
    assert.equal(g.requests.length, 0);
  }
});

test("AppImage: downloads next to itself, checks it, and replaces itself", async () => {
  const g = github();
  const { dir, file } = appImage();
  const seen = [];
  const inst = createInstaller({ fetch: g.fetch, kind: "appimage", appImagePath: file, tempDir: tmp(), onChange: (s) => seen.push(s.phase) });
  const st = await inst.install("1.2.0");
  assert.equal(st.phase, "ready");
  assert.equal(st.error, null);
  assert.equal(fs.readFileSync(file, "utf8"), "new version");
  assert.equal(fs.statSync(file).mode & 0o777, 0o755);
  assert.deepEqual(fs.readdirSync(dir), ["Kotoba.AppImage"]); // no temp file left
  assert.equal(inst.pending(), "1.2.0");
  assert.ok(seen.includes("downloading") && seen.at(-1) === "ready");
  assert.deepEqual(
    g.requests.map((r) => r.url),
    [`${BASE}/release.json`, `${BASE}/Kotoba-1.2.0-x86_64.AppImage`],
  );
  for (const { opts } of g.requests) {
    assert.equal(opts.headers["User-Agent"], "Kotoba");
    assert.equal(opts.credentials, "omit");
  }
});

test("AppImage: the new file is on the disk before it takes the old one's place", async () => {
  const { file } = appImage();
  const did = [];
  const real = fs.promises;
  const spy = {
    ...real,
    open: async (...args) => {
      const fh = await real.open(.../** @type {[string]} */ (args));
      const sync = fh.sync.bind(fh);
      fh.sync = async () => (did.push("sync"), sync());
      return fh;
    },
    rename: async (from, to) => (did.push("rename"), real.rename(from, to)),
  };
  const inst = createInstaller({ fetch: github().fetch, kind: "appimage", appImagePath: file, tempDir: tmp(), fs: spy });
  assert.equal((await inst.install("1.2.0")).phase, "ready");
  assert.deepEqual(did, ["sync", "rename"]);
});

test("a download that doesn't match release.json is deleted, and the AppImage is left alone", async () => {
  for (const body of [Buffer.from("bad version"), Buffer.from("new version, and more")]) {
    const g = github({ body });
    const { dir, file } = appImage();
    const st = await createInstaller({ fetch: g.fetch, kind: "appimage", appImagePath: file, tempDir: tmp() }).install("1.2.0");
    assert.equal(st.phase, "error");
    assert.equal(st.code, "mismatch");
    assert.match(st.error, /didn't match/);
    assert.equal(fs.readFileSync(file, "utf8"), "old version");
    assert.deepEqual(fs.readdirSync(dir), ["Kotoba.AppImage"]);
  }
});

test("an AppImage in a folder Kotoba can't write to falls back to the link, without downloading", async (t) => {
  if (process.getuid && process.getuid() === 0) return t.skip("root can write anywhere");
  const g = github();
  const { dir, file } = appImage();
  fs.chmodSync(dir, 0o555);
  try {
    const st = await createInstaller({ fetch: g.fetch, kind: "appimage", appImagePath: file, tempDir: tmp() }).install("1.2.0");
    assert.equal(st.phase, "error");
    assert.equal(st.code, "unwritable");
    assert.ok(st.error.includes(dir));
    assert.deepEqual(
      g.requests.map((r) => r.url),
      [`${BASE}/release.json`],
    );
    assert.equal(fs.readFileSync(file, "utf8"), "old version");
  } finally {
    fs.chmodSync(dir, 0o755);
  }
});

test("a release without release.json, or without this kind of file, says so", async () => {
  const { file } = appImage();
  let st = await createInstaller({ fetch: github({ manifestStatus: 404 }).fetch, kind: "appimage", appImagePath: file, tempDir: tmp() }).install("1.2.0");
  assert.equal(st.code, "no-manifest");
  const onlyDeb = { ...MANIFEST, files: MANIFEST.files.filter((f) => f.kind === "deb") };
  st = await createInstaller({ fetch: github({ manifest: onlyDeb }).fetch, kind: "appimage", appImagePath: file, tempDir: tmp() }).install("1.2.0");
  assert.equal(st.code, "no-file");
  st = await createInstaller({ fetch: github({ manifestStatus: 500 }).fetch, kind: "appimage", appImagePath: file, tempDir: tmp() }).install("1.2.0");
  assert.equal(st.code, "busy");
  const offline = async () => {
    throw new TypeError("fetch failed");
  };
  st = await createInstaller({ fetch: offline, kind: "appimage", appImagePath: file, tempDir: tmp() }).install("1.2.0");
  assert.equal(st.code, "offline");
});

test("Windows: the checked installer runs silently, per user, into the install folder, once", async () => {
  const g = github();
  const tempDir = tmp();
  const spawned = [];
  const execPath = path.join(tmp(), "Programs", "Kotoba", "Kotoba.exe");
  const inst = createInstaller({
    fetch: g.fetch,
    kind: "nsis",
    tempDir,
    execPath,
    spawn: (cmd, args, opts) => {
      spawned.push({ cmd, args, opts });
      return { unref() {} };
    },
  });
  const st = await inst.install("1.2.0");
  assert.equal(st.phase, "ready");
  const installer = path.join(tempDir, "kotoba-update", "Kotoba-1.2.0-windows-x64-setup.exe");
  assert.equal(fs.readFileSync(installer, "utf8"), "new version");
  assert.equal(spawned.length, 0); // nothing runs before Kotoba has stopped
  assert.equal(inst.pending(), "1.2.0");
  assert.equal(inst.runInstaller({ restart: true }), true);
  assert.equal(inst.runInstaller({ restart: true }), false);
  assert.deepEqual(spawned, [
    {
      cmd: installer,
      args: ["/S", "--updated", "--force-run", `/D=${path.dirname(execPath)}`],
      opts: { detached: true, stdio: "ignore", windowsVerbatimArguments: true },
    },
  ]);
  assert.equal(inst.pending(), null);
});

test("Windows, Later: quitting runs the installer without starting the new version", async () => {
  const spawned = [];
  const inst = createInstaller({
    fetch: github().fetch,
    kind: "nsis",
    tempDir: tmp(),
    execPath: "/x/Kotoba.exe",
    spawn: (cmd, args) => spawned.push(args),
  });
  assert.equal(inst.runInstaller({ restart: false }), false); // nothing downloaded yet
  await inst.install("1.2.0");
  inst.runInstaller({ restart: false });
  assert.deepEqual(spawned, [["/S", "--updated", "/D=/x"]]);
});

test("cancelling stops the download and leaves nothing behind", async () => {
  const { dir, file } = appImage();
  let release;
  const fetch = async (url) => {
    if (url.endsWith("release.json")) return { ok: true, status: 200, json: async () => MANIFEST };
    return {
      ok: true,
      status: 200,
      body: (async function* () {
        yield new Uint8Array(PAYLOAD.subarray(0, 4));
        await new Promise((r) => (release = r));
        yield new Uint8Array(PAYLOAD.subarray(4));
      })(),
    };
  };
  const inst = createInstaller({ fetch, kind: "appimage", appImagePath: file, tempDir: tmp() });
  const done = inst.install("1.2.0");
  while (!release) await new Promise((r) => setTimeout(r, 5));
  inst.cancel();
  release();
  const st = await done;
  assert.equal(st.phase, "idle");
  assert.equal(st.error, null);
  assert.equal(fs.readFileSync(file, "utf8"), "old version");
  assert.deepEqual(fs.readdirSync(dir), ["Kotoba.AppImage"]);
});

test("only plain versions are installed", async () => {
  const g = github();
  const inst = createInstaller({ fetch: g.fetch, kind: "appimage", appImagePath: appImage().file, tempDir: tmp() });
  for (const v of ["latest-build", "../1.2.0", "1.2", 3]) await assert.rejects(inst.install(/** @type {any} */ (v)));
  assert.equal(g.requests.length, 0);
});

test("a test build comes from its own pre-release; one that is gone is said plainly", async () => {
  const TEST = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures/test-build/release.json"), "utf8"));
  const base = "https://github.com/Hylkw213/Kotoba/releases/download/test-1.3.0-dev.7";
  assert.equal(downloadBase("1.3.0-dev.7"), base);
  const requests = [];
  const fetch = async (url) => {
    requests.push(url);
    if (url === `${base}/release.json`) return { ok: true, status: 200, json: async () => TEST };
    if (!url.startsWith(base)) return { ok: false, status: 404 };
    return { ok: true, status: 200, body: (async function* () { yield new Uint8Array(PAYLOAD); })() };
  };
  const { file } = appImage();
  let st = await createInstaller({ fetch, kind: "appimage", appImagePath: file, tempDir: tmp() }).install("1.3.0-dev.7");
  assert.equal(st.phase, "ready");
  assert.deepEqual(requests, [`${base}/release.json`, `${base}/Kotoba-1.3.0-dev.7-x86_64.AppImage`]);
  st = await createInstaller({ fetch, kind: "appimage", appImagePath: appImage().file, tempDir: tmp() }).install("1.3.0-dev.6");
  assert.equal(st.code, "gone");
  assert.match(st.error, /no longer on GitHub/);
});

test("what earlier updates left is gone at startup, and only that", async () => {
  const temp = tmp();
  const dir = path.join(temp, "kotoba-update");
  fs.mkdirSync(dir);
  fs.writeFileSync(path.join(dir, "Kotoba-1.1.0-windows-x64-setup.exe"), "old");
  fs.writeFileSync(path.join(temp, "other"), "x");
  await createInstaller({ fetch: github().fetch, kind: "nsis", tempDir: temp }).cleanup();
  assert.deepEqual(fs.readdirSync(temp), ["other"]);

  const { file, dir: appDir } = appImage();
  fs.writeFileSync(path.join(appDir, ".Kotoba.AppImage.update"), "half");
  await createInstaller({ fetch: github().fetch, kind: "appimage", appImagePath: file, tempDir: temp }).cleanup();
  assert.deepEqual(fs.readdirSync(appDir), ["Kotoba.AppImage"]);
  assert.deepEqual(fs.readdirSync(temp), ["other"]);
  await createInstaller({ fetch: github().fetch, kind: "deb", tempDir: temp }).cleanup();
});

test("a stalled or dropped download, and a full disk, say so; the old version stays", async () => {
  const manifest = { version: "1.2.0", schema: 44, files: [{ name: "K.AppImage", kind: "appimage", size: 100, sha256: "a".repeat(64) }] };
  const withBody = (body) => async (url, { signal }) =>
    url.endsWith("release.json") ? { ok: true, status: 200, json: async () => manifest } : { ok: true, status: 200, body: body(signal) };
  const quick = { setTimer: (fn, ms) => setTimeout(fn, ms === 30_000 ? ms : 0) };
  const run = async (body, extra = {}) => {
    const { file, dir } = appImage();
    const st = await createInstaller({ fetch: withBody(body), kind: "appimage", appImagePath: file, tempDir: tmp(), ...extra }).install("1.2.0");
    assert.equal(st.phase, "error");
    assert.equal(fs.readFileSync(file, "utf8"), "old version");
    assert.deepEqual(fs.readdirSync(dir), ["Kotoba.AppImage"]);
    return st;
  };
  // Like Electron's fetch: an aborted body throws its own error, not the reason.
  let stall = () => {};
  const stalled = run(
    async function* (signal) {
      yield new Uint8Array(4);
      setTimeout(stall, 5);
      await new Promise((r) => signal.addEventListener("abort", r));
      throw new Error("net::ERR_ABORTED");
    },
    // The stall is 30 s; the waits before going on are over at once.
    { setTimer: (fn, ms) => (ms === 30_000 ? (stall = fn) : setTimeout(fn, 0)), clearTimer: () => {} },
  );
  assert.match((await stalled).error, /download stopped/);
  const dropped = await run(async function* () {
    yield new Uint8Array(4);
    throw new Error("net::ERR_CONNECTION_RESET");
  }, quick);
  assert.match(dropped.error, /Check your internet connection/);
  const full = await run(
    async function* () {
      yield new Uint8Array(4);
    },
    {
      fs: {
        ...fs.promises,
        open: async (...a) => {
          const fh = await fs.promises.open(.../** @type {[string]} */ (a));
          return { write: async () => { throw Object.assign(new Error("ENOSPC: no space left"), { code: "ENOSPC" }); }, close: () => fh.close() };
        },
      },
    },
  );
  assert.equal(full.code, "disk-full");
  assert.match(full.error, /free disk space/);
});

test("a version that is ready already is ready again after another step (#358)", async () => {
  const g = github();
  const { file } = appImage();
  const inst = createInstaller({ fetch: g.fetch, kind: "appimage", appImagePath: file, tempDir: tmp() });
  await inst.install("1.2.0");
  const asked = g.requests.length;
  inst.report({ phase: "backup", version: "1.2.0", error: null, code: null, received: 0, total: 0 });
  assert.equal((await inst.install("1.2.0")).phase, "ready");
  assert.equal(g.requests.length, asked); // not downloaded again
});

// A server that sends `cut` bytes a time and then breaks off.
function flaky({ cut, ranges = true, forget = false }) {
  const payload = Buffer.from("0123456789".repeat(10));
  const sha256 = require("node:crypto").createHash("sha256").update(payload).digest("hex");
  const manifest = { version: "1.2.0", schema: 44, files: [{ name: "K.AppImage", kind: "appimage", size: payload.length, sha256 }] };
  const g = { asked: [], waits: [], payload };
  g.fetch = async (url, opts) => {
    if (url.endsWith("release.json")) return { ok: true, status: 200, json: async () => manifest };
    const range = opts.headers.Range;
    g.asked.push(range || "all");
    const from = range && ranges ? Number(/^bytes=(\d+)-$/.exec(range)[1]) : 0;
    const headers = new Headers(from ? { "content-range": `bytes ${from}-${payload.length - 1}/${payload.length}` } : {});
    const to = from + cut(g.asked.length);
    return {
      ok: true,
      status: from ? 206 : 200,
      headers,
      body: (async function* () {
        for (let i = from; i < Math.min(to, payload.length); i += 7) yield new Uint8Array(payload.subarray(i, Math.min(i + 7, to, payload.length)));
        if (to < payload.length && !forget) throw new Error("net::ERR_CONNECTION_RESET");
      })(),
    };
  };
  g.setTimer = (fn, ms) => (ms === 30_000 ? setTimeout(fn, ms) : (g.waits.push(ms), setTimeout(fn, 0)));
  return g;
}

test("a download that breaks off goes on where it was", async () => {
  for (const forget of [false, true]) {
    const g = flaky({ cut: () => 30, forget }); // forget: closed early, without an error
    const { file, dir } = appImage();
    const st = await createInstaller({ fetch: g.fetch, kind: "appimage", appImagePath: file, tempDir: tmp(), setTimer: g.setTimer }).install("1.2.0");
    assert.equal(st.phase, "ready", String(st.error));
    assert.deepEqual(g.asked, ["all", "bytes=30-", "bytes=60-", "bytes=90-"]);
    assert.deepEqual(fs.readFileSync(file), g.payload);
    assert.deepEqual(fs.readdirSync(dir), ["Kotoba.AppImage"]);
  }
});

test("a server that can't go on halfway starts over; one that never gets further is given up on", async () => {
  const over = flaky({ cut: (n) => (n === 1 ? 30 : 100), ranges: false });
  const a = appImage();
  const opts = (g, file) => ({ fetch: g.fetch, kind: "appimage", appImagePath: file, tempDir: tmp(), setTimer: g.setTimer });
  assert.equal((await createInstaller(opts(over, a.file)).install("1.2.0")).phase, "ready");
  assert.deepEqual(fs.readFileSync(a.file), over.payload);

  // 40 bytes, then 30, then 40...: never more than the first time.
  const never = flaky({ cut: (n) => (n % 2 ? 40 : 30), ranges: false });
  const b = appImage();
  const st = await createInstaller(opts(never, b.file)).install("1.2.0");
  assert.equal(st.code, "stopped");
  assert.deepEqual(never.waits, [1000, 3000, 10_000, 25_000]);
  assert.equal(fs.readFileSync(b.file, "utf8"), "old version");
  assert.deepEqual(fs.readdirSync(b.dir), ["Kotoba.AppImage"]);
});

test("cancelling another version leaves the one that was ready before it ready", async () => {
  const { file } = appImage();
  let hang = false;
  const g = github();
  const inst = createInstaller({
    fetch: (url, opts) => (hang ? new Promise((_, no) => opts.signal.addEventListener("abort", () => no(opts.signal.reason))) : g.fetch(url, opts)),
    kind: "appimage",
    appImagePath: file,
    tempDir: tmp(),
  });
  await inst.install("1.2.0");
  hang = true;
  const other = inst.install("1.3.0");
  await new Promise((r) => setTimeout(r, 10));
  inst.cancel();
  await other;
  assert.deepEqual([inst.state().phase, inst.state().version, inst.pending()], ["ready", "1.2.0", "1.2.0"]);
  inst.report({ phase: "backup", version: "1.3.0" });
  inst.report({ phase: "idle", version: null });
  assert.deepEqual([inst.state().phase, inst.state().version], ["ready", "1.2.0"]);
});

test("cancelling between two tries stops at once", async () => {
  const g = flaky({ cut: () => 30 });
  const { file, dir } = appImage();
  let inst = /** @type {any} */ (null);
  // The wait never ends by itself.
  const setTimer = (fn, ms) => (ms === 30_000 ? setTimeout(fn, ms) : (setImmediate(() => inst.cancel()), undefined));
  inst = createInstaller({ ...{ fetch: g.fetch, kind: "appimage", appImagePath: file, tempDir: tmp() }, setTimer });
  assert.equal((await inst.install("1.2.0")).phase, "idle");
  assert.equal(g.asked.length, 1);
  assert.deepEqual(fs.readdirSync(dir), ["Kotoba.AppImage"]);
});

test("an AppImage that was moved while Kotoba is open isn't installed in its old place", async () => {
  const { file, dir } = appImage();
  const g = github();
  fs.renameSync(file, path.join(dir, "Moved.AppImage"));
  const st = await createInstaller({ fetch: g.fetch, kind: "appimage", appImagePath: file, tempDir: tmp() }).install("1.2.0");
  assert.equal(st.code, "moved");
  assert.match(st.error, /moved or renamed/);
  assert.equal(g.requests.length, 1); // release.json only
  assert.deepEqual(fs.readdirSync(dir), ["Moved.AppImage"]);
});

test("one 5xx from GitHub is asked again; two are an error", async () => {
  for (const what of ["release.json", ".AppImage"]) {
    for (const [times, phase] of /** @type {[number, string][]} */ ([[1, "ready"], [2, "error"]])) {
      const g = github();
      const { file } = appImage();
      let left = times;
      const fetch = async (url, opts) => (url.endsWith(what) && left-- > 0 ? { ok: false, status: 502 } : g.fetch(url, opts));
      const st = await createInstaller({ fetch, kind: "appimage", appImagePath: file, tempDir: tmp(), setTimer: (fn, ms) => setTimeout(fn, ms === 30_000 ? ms : 0) }).install("1.2.0");
      assert.equal(st.phase, phase, `${what} x${times}`);
    }
  }
});

test("Windows: an installer that is gone or can't run is told, not a crash", async () => {
  const inst = createInstaller({ fetch: github().fetch, kind: "nsis", tempDir: tmp(), execPath: "/x/Kotoba.exe", spawn: () => require("node:child_process").spawn("/nowhere/setup.exe") });
  await inst.install("1.2.0");
  assert.equal(await new Promise((r) => inst.runInstaller({ restart: true, onStarted: r })), false);
  const throws = createInstaller({ fetch: github().fetch, kind: "nsis", tempDir: tmp(), execPath: "/x/Kotoba.exe", spawn: () => { throw new Error("EACCES"); } });
  await throws.install("1.2.0");
  assert.equal(await new Promise((r) => throws.runInstaller({ restart: true, onStarted: r })), false);
});
