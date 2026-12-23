// The phone app in the worktree hub (issue #343): one shared, headless
// Android emulator, each worktree's own apps/mobile built and run on it with
// `flutter run` (hot reload on save), paired with that worktree's api, and
// its screen, touch, keys and sound passed to a page in the browser
// (http://<name>.localhost:7000/__hub/phone, phone.html).
//
// - The emulator: an AVD of the hub's own (Pixel 7, the newest Google APIs
//   x86_64 image in the SDK, so Google's text-to-speech is there) in
//   <state>/_phone/avd, started on first use with software rendering
//   (gfxstream's host GPU path crashed with Flutter on it) and gRPC on
//   127.0.0.1 with a token. It stays up until the hub stops or the page's
//   "Shut down" is pressed.
// - One worktree's app runs at a time: the desktop side dials the phone on
//   127.0.0.1:47800-47803, passed on into the emulator, so two apps would
//   answer each other's desktops. Starting another stops the one before;
//   both stay installed. The hub itself listens on those ports, so it can
//   cut the two apart ("In reach" on the page), as leaving the Wi-Fi does.
// - Each worktree's build is its own app, app.kotoba.companion.hub_<name>
//   (KOTOBA_APP_ID_SUFFIX in apps/mobile/android/app/build.gradle.kts), so
//   each keeps its own phone data, as each keeps its own desktop data.
// - The desktop side is the worktree's own apps/desktop/scripts/
//   phone-dev-server.js on its hub api (--api-port), as `just mobile-linux`
//   does with the real app, with its identity in <state>/<name>/phone-desktop
//   so the pairing survives restarts.

import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { EmulatorClient, decode, touch, key, wheel } from "./grpc.mjs";

const run = promisify(execFile);
const HOME = os.homedir();
const SDK = process.env.ANDROID_HOME || process.env.ANDROID_SDK_ROOT || path.join(HOME, "Android/Sdk");
const ADB = path.join(SDK, "platform-tools/adb");
const EMULATOR = path.join(SDK, "emulator/emulator");
const AVD_NAME = "kotoba-hub";
const CONSOLE_PORT = Number(process.env.KOTOBA_HUB_EMULATOR_PORT || 5580);
const GRPC_PORT = Number(process.env.KOTOBA_HUB_GRPC_PORT || 8580);
const SERIAL = `emulator-${CONSOLE_PORT}`;
const PHONE_PORTS = [47800, 47801, 47802, 47803]; // apps/desktop/src/phone/dialer.js

/** The app id a worktree's build gets on the emulator. */
export const packageFor = (name) => `app.kotoba.companion.hub_${name.replace(/[^a-z0-9]+/gi, "_").toLowerCase()}`;

export function createPhone({ STATE, log, startProc, stopProc, savePids, worktree, ensureWorktree }) {
  const DIR = path.join(STATE, "_phone");
  const AVD_HOME = path.join(DIR, "avd");
  const emu = { status: "stopped", step: "", error: null, proc: null, client: null, size: null, starting: null };
  const runs = new Map(); // worktree name -> { status, step, error, flutter, pds, appId, pkg, watcher }
  let inputs = null;
  // The "Wi-Fi" between the desktop side and the phone: see openLink.
  const link = { servers: [], sockets: new Set(), forwards: [], reach: true };

  const adb = (...args) => run(ADB, ["-s", SERIAL, ...args], { timeout: 60_000 }).then((r) => r.stdout);

  // ---------------------------------------------------------- emulator

  async function javaHome() {
    if (process.env.JAVA_HOME) return process.env.JAVA_HOME;
    try {
      const { stdout } = await run("flutter", ["config", "--list"], { timeout: 60_000 });
      return /jdk-dir: (\S+)/.exec(stdout)?.[1] ?? null;
    } catch { return null; }
  }

  /** The newest Google APIs x86_64 system image in the SDK. */
  function systemImage() {
    const root = path.join(SDK, "system-images");
    const found = [];
    for (const api of fs.existsSync(root) ? fs.readdirSync(root) : []) {
      for (const tag of ["google_apis", "google_apis_playstore"]) {
        if (fs.existsSync(path.join(root, api, tag, "x86_64", "system.img"))) found.push({ api, tag, n: Number(api.replace(/\D/g, "")) || 0 });
      }
    }
    found.sort((a, b) => b.n - a.n || (a.tag === "google_apis" ? -1 : 1));
    return found[0] ? `system-images;${found[0].api};${found[0].tag};x86_64` : null;
  }

  async function ensureAvd() {
    const ini = path.join(AVD_HOME, `${AVD_NAME}.ini`);
    if (fs.existsSync(ini)) {
      // The .ini names its folder by absolute path: keep it right if the
      // state folder moved.
      const text = fs.readFileSync(ini, "utf8");
      const want = `path=${path.join(AVD_HOME, `${AVD_NAME}.avd`)}`;
      if (!text.includes(want + "\n")) fs.writeFileSync(ini, text.replace(/^path=.*$/m, want));
      return;
    }
    const image = systemImage();
    if (!image) throw new Error(`no Google APIs x86_64 system image in ${SDK}: sdkmanager "system-images;android-36;google_apis;x86_64"`);
    const avdmanager = path.join(SDK, "cmdline-tools/latest/bin/avdmanager");
    if (!fs.existsSync(avdmanager)) throw new Error(`no avdmanager in ${SDK}/cmdline-tools/latest`);
    fs.mkdirSync(AVD_HOME, { recursive: true });
    const java = await javaHome();
    emu.step = `making the emulator (${image.split(";")[1]})`;
    await new Promise((resolve, reject) => {
      const p = execFile(avdmanager, ["create", "avd", "-n", AVD_NAME, "-k", image, "-d", "pixel_7"], {
        env: { ...process.env, ANDROID_AVD_HOME: AVD_HOME, ...(java ? { JAVA_HOME: java } : {}) }, timeout: 120_000,
      }, (err, _o, stderr) => (err ? reject(new Error(`avdmanager: ${String(stderr || err.message).trim().split("\n").pop()}`)) : resolve()));
      p.stdin.end("no\n"); // "custom hardware profile?"
    });
    const conf = path.join(AVD_HOME, `${AVD_NAME}.avd`, "config.ini");
    // A keyboard, so typing in the page reaches text fields; 3 GB like a real phone.
    const text = fs.readFileSync(conf, "utf8").replace(/^hw\.keyboard=.*$/m, "hw.keyboard=yes").replace(/^hw\.ramSize=.*$/m, "hw.ramSize=3G");
    fs.writeFileSync(conf, text);
    log(`phone: made the emulator ${AVD_NAME} (${image}) in ${AVD_HOME}`);
  }

  /** The emulator's discovery file (it writes one per running emulator), if
   * it is ours: { pid, token }. */
  function discovery() {
    const dir = path.join(process.env.XDG_RUNTIME_DIR || os.tmpdir(), "avd", "running");
    for (const f of fs.existsSync(dir) ? fs.readdirSync(dir) : []) {
      const m = /^pid_(\d+)\.ini$/.exec(f);
      if (!m) continue;
      let text;
      try { text = fs.readFileSync(path.join(dir, f), "utf8"); } catch { continue; }
      const get = (k) => new RegExp(`^${k.replace(".", "\\.")}=(.*)$`, "m").exec(text)?.[1];
      if (path.resolve(get("avd.dir") || "") !== path.join(AVD_HOME, `${AVD_NAME}.avd`)) continue;
      try { process.kill(Number(m[1]), 0); } catch { continue; } // stale
      return { pid: Number(m[1]), token: get("grpc.token"), port: Number(get("grpc.port")) };
    }
    return null;
  }

  async function booted() {
    try { return (await adb("shell", "getprop", "sys.boot_completed")).trim() === "1"; } catch { return false; }
  }

  async function ensureEmulator() {
    if (emu.status === "running" && discovery()) return;
    if (emu.starting) return emu.starting;
    emu.starting = (async () => {
      emu.status = "starting";
      emu.error = null;
      try {
        if (!fs.existsSync(EMULATOR) || !fs.existsSync(ADB)) throw new Error(`no Android SDK emulator/adb in ${SDK} (set ANDROID_HOME)`);
        await ensureAvd();
        let found = discovery(); // still up from an earlier hub
        if (!found) {
          emu.step = "starting the emulator";
          emu.proc = startProc("_phone", "emulator", EMULATOR, [
            "-avd", AVD_NAME, "-no-window", "-no-boot-anim", "-gpu", "swiftshader_indirect",
            "-port", String(CONSOLE_PORT), "-grpc", String(GRPC_PORT), "-grpc-use-token",
          ], { cwd: DIR, env: { ANDROID_AVD_HOME: AVD_HOME } });
          savePids();
          const end = Date.now() + 60_000;
          while (!(found = discovery()) && Date.now() < end) {
            if (emu.proc.exitCode !== null) throw new Error("the emulator quit: see the emulator log");
            await sleep(500);
          }
          if (!found) throw new Error("the emulator didn't start: see the emulator log");
        }
        emu.step = "Android is booting";
        const end = Date.now() + 180_000;
        while (!(await booted())) {
          if (Date.now() > end) throw new Error("Android didn't finish booting in 3 minutes: see the emulator log");
          if (emu.proc && emu.proc.exitCode !== null) throw new Error("the emulator quit: see the emulator log");
          await sleep(1000);
        }
        emu.client?.close();
        emu.client = new EmulatorClient(found.port || GRPC_PORT, found.token);
        inputs = null;
        const st = await emu.client.status();
        emu.size = { width: st.width || 1080, height: st.height || 2400 };
        // Stay awake while the page is open (it's a test phone, on a desk).
        await adb("shell", "svc", "power", "stayon", "true").catch(() => {});
        await adb("shell", "settings", "put", "system", "screen_off_timeout", "1800000").catch(() => {});
        // Android starts at media volume 5 of 15, barely audible in the page
        // (about 30 dB down): full here, the page's slider does the rest.
        // (`cmd media_session volume --set` didn't take on Android 16.)
        await adb("shell", "cmd", "audio", "set-volume", "3", "15").catch((e) => log(`phone: media volume: ${e.message}`));
        emu.status = "running";
        emu.step = "";
        log(`phone: emulator running (${SERIAL}, gRPC ${found.port || GRPC_PORT})`);
      } catch (e) {
        emu.status = "failed";
        emu.error = e.message;
        throw e;
      }
    })().finally(() => { emu.starting = null; });
    return emu.starting;
  }

  async function stopEmulator() {
    await Promise.all([...runs.keys()].map(stop));
    emu.client?.close();
    emu.client = null;
    inputs = null;
    if (discovery()) await adb("emu", "kill").catch(() => {});
    if (emu.proc) await stopProc(emu.proc, 20_000);
    emu.proc = null;
    emu.status = "stopped";
    emu.step = "";
    savePids();
  }

  // ---------------------------------------------------------- one worktree's app

  function logLine(name, line) {
    fs.appendFileSync(path.join(STATE, name, "phone.log"), line.endsWith("\n") ? line : line + "\n");
  }

  /** flutter run --machine speaks JSON lines ([{"event":...}]); the rest
   * is its log. */
  function onFlutterLine(name, r, line) {
    if (!line.startsWith("[{")) { logLine(name, line); return; }
    let msgs;
    try { msgs = JSON.parse(line); } catch { logLine(name, line); return; }
    for (const m of msgs) {
      const p = m.params || {};
      if (m.event === "app.start") r.appId = p.appId;
      else if (m.event === "app.progress" && p.message && !p.finished) r.step = p.message.replace(/\.\.\.$/, "");
      else if (m.event === "app.started") { r.status = "running"; r.step = ""; r.reloadedAt = Date.now(); log(`phone: ${name} running on the emulator`); }
      else if (m.event === "app.log" && p.log) logLine(name, p.log);
      else if (m.event === "daemon.logMessage" && p.message) logLine(name, `${p.level}: ${p.message}`);
      else if (m.event === "app.stop" && r.status !== "stopping") { r.status = "failed"; r.error = "the app stopped: see the phone log"; }
      if (m.id !== undefined && r.pending?.has(m.id)) {
        const done = r.pending.get(m.id);
        r.pending.delete(m.id);
        done(m.error ? new Error(String(m.error)) : m.result);
      }
    }
  }

  function lines(stream, fn) {
    let buf = "";
    stream.setEncoding("utf8");
    stream.on("data", (chunk) => {
      buf += chunk;
      let i;
      while ((i = buf.indexOf("\n")) >= 0) { fn(buf.slice(0, i).replace(/\r$/, "")); buf = buf.slice(i + 1); }
    });
  }

  /** Listens on the phone's ports and passes connections on into the
   * emulator (adb forwards on free ports of their own). */
  async function openLink() {
    await closeLink();
    link.reach = true;
    for (const p of PHONE_PORTS) {
      await adb("forward", "--remove", `tcp:${p}`).catch(() => {}); // an older hub's
      const to = Number((await adb("forward", "tcp:0", `tcp:${p}`)).trim());
      link.forwards.push(to);
      const server = net.createServer((sock) => {
        if (!link.reach) return sock.destroy();
        const up = net.connect(to, "127.0.0.1");
        for (const [a, b] of [[sock, up], [up, sock]]) {
          link.sockets.add(a);
          a.on("error", () => {});
          a.on("close", () => { link.sockets.delete(a); b.destroy(); });
          a.pipe(b);
        }
      });
      link.servers.push(server);
      await new Promise((resolve, reject) => {
        server.once("error", (e) => reject(new Error(e.code === "EADDRINUSE" ? `port ${p} is taken: is another hub's phone or \`just mobile-linux\` running?` : e.message)));
        server.listen(p, "127.0.0.1", resolve);
      });
    }
  }

  async function closeLink() {
    const { servers, forwards } = link;
    link.servers = [];
    link.forwards = [];
    for (const s of servers) s.close();
    for (const s of link.sockets) s.destroy();
    if (discovery()) await Promise.all(forwards.map((p) => adb("forward", "--remove", `tcp:${p}`).catch(() => {})));
  }

  /** Whether the desktop side can reach the phone. Off drops what is open. */
  function setReach(name, on) {
    if (runs.get(name)?.status !== "running") throw new Error("the phone app isn't running");
    link.reach = on;
    if (!on) for (const s of link.sockets) s.destroy();
  }

  async function start(name) {
    const cur = runs.get(name);
    if (cur && ["starting", "running"].includes(cur.status)) return;
    for (const other of [...runs.keys()]) if (other !== name) await stop(other);
    const wt = worktree(name);
    const pkg = packageFor(name);
    const r = { status: "starting", step: "", error: null, pkg, appId: null, pending: new Map(), seq: 0 };
    runs.set(name, r);
    const mobile = path.join(wt.path, "apps/mobile");
    const desktop = path.join(wt.path, "apps/desktop");
    fs.mkdirSync(path.join(STATE, name), { recursive: true });
    logLine(name, `\n===== ${new Date().toISOString()} phone: ${pkg}`);
    try {
      const pds = path.join(desktop, "scripts/phone-dev-server.js");
      if (!fs.existsSync(path.join(mobile, "pubspec.yaml"))) throw new Error("this worktree has no apps/mobile");
      if (!fs.readFileSync(pds, "utf8").includes("api-port")) throw new Error("this worktree is older than the hub's phone (#343): rebase it on dev");

      r.step = "the desktop side (its app)";
      await Promise.all([ensureWorktree(name), (async () => { await ensureEmulator(); })()]);
      if (r.status !== "starting") return;

      if (!fs.existsSync(path.join(desktop, "node_modules/selfsigned"))) {
        r.step = "npm ci in apps/desktop (first phone start of this worktree)";
        const npm = startProc(name, "setup", "npm", ["ci", "--no-audit", "--no-fund"], { cwd: desktop, env: { ELECTRON_SKIP_BINARY_DOWNLOAD: "1" } });
        r.setup = npm;
        const { code } = await npm.exited;
        r.setup = null;
        if (r.status !== "starting") return;
        if (code !== 0) throw new Error("npm ci in apps/desktop failed: see the setup log");
      }

      r.step = "pairing";
      r.pds = startProc(name, "phone-desktop", process.execPath, [
        pds, "--api-port", String(wt.ports.api), "--data-dir", path.join(STATE, name, "phone-desktop"), "--extra-hosts", "127.0.0.1",
      ], { cwd: desktop, env: {}, stdout: "pipe", stderr: "pipe" });
      savePids();
      lines(r.pds.stderr, (l) => {
        fs.appendFileSync(path.join(STATE, name, "phone-desktop.log"), l + "\n");
        const m = /^\[phone\] \{"type":"(connected|disconnected)"/.exec(l);
        if (m) r.connected = m[1] === "connected";
      });
      const uri = await new Promise((resolve, reject) => {
        const t = setTimeout(() => reject(new Error("the desktop side gave no pairing link: see the phone-desktop log")), 30_000);
        lines(r.pds.stdout, (l) => {
          const m = /"uri":"([^"]+)"/.exec(l);
          if (m) { clearTimeout(t); resolve(m[1]); }
        });
        r.pds.exited.then(() => { clearTimeout(t); reject(new Error("the desktop side quit: see the phone-desktop log")); });
      });
      await openLink();

      // flutter pub get rewrites pubspec.lock's sdk line with a newer local
      // SDK; put it back so the hub doesn't leave the worktree dirty.
      r.step = "flutter pub get";
      const lockClean = await run("git", ["-C", mobile, "diff", "--quiet", "--", "pubspec.lock"]).then(() => true, () => false);
      const pub = startProc(name, "phone-build", "flutter", ["pub", "get"], { cwd: mobile, env: {} });
      r.setup = pub;
      const { code } = await pub.exited;
      r.setup = null;
      if (lockClean) await run("git", ["-C", mobile, "checkout", "--", "pubspec.lock"]).catch(() => {});
      if (r.status !== "starting") return;
      if (code !== 0) throw new Error("flutter pub get failed: see the phone-build log");

      r.step = "building (the first build of a worktree takes a few minutes)";
      r.flutter = startProc(name, "phone", "flutter", [
        "run", "--no-pub", "--machine", "-d", SERIAL,
        `--dart-define=KOTOBA_PAIR_URI=${uri}`, `--dart-define=KOTOBA_APP_ID=${pkg}`,
      ], {
        cwd: mobile,
        env: { KOTOBA_APP_ID_SUFFIX: pkg.slice("app.kotoba.companion".length), KOTOBA_APP_LABEL: `Kotoba ${name}` },
        stdin: "pipe", stdout: "pipe",
      });
      savePids();
      lines(r.flutter.stdout, (l) => onFlutterLine(name, r, l));
      r.flutter.exited.then(({ code: c, sig }) => {
        if (runs.get(name) !== r || r.status === "stopping") return;
        r.status = "failed";
        r.error = `flutter run exited (${sig || c}): see the phone log`;
        stopProc(r.pds);
        closeLink();
      });
      // Hot reload on save, as Vite does for the web app.
      let timer = null;
      try {
        r.watcher = fs.watch(path.join(mobile, "lib"), { recursive: true }, () => {
          clearTimeout(timer);
          timer = setTimeout(() => { if (r.status === "running") reload(name, false).catch(() => {}); }, 400);
        });
      } catch { /* no recursive watch: the Reload button still works */ }
    } catch (e) {
      if (runs.get(name) !== r) return;
      r.status = "failed";
      r.error = e.message;
      await Promise.all([r.flutter, r.pds, r.setup].map((c) => stopProc(c)));
      await closeLink();
      savePids();
    }
  }

  function command(r, method, params) {
    const id = ++r.seq;
    return new Promise((resolve, reject) => {
      r.pending.set(id, (res) => (res instanceof Error ? reject(res) : resolve(res)));
      r.flutter.stdin.write(JSON.stringify([{ id, method, params }]) + "\n");
      setTimeout(() => { if (r.pending.delete(id)) reject(new Error(`${method}: no answer`)); }, 120_000);
    });
  }

  /** Hot reload (full = false) or hot restart (full = true). */
  async function reload(name, full) {
    const r = runs.get(name);
    if (!r || r.status !== "running" || !r.appId) throw new Error("the phone app isn't running");
    r.step = full ? "restarting" : "reloading";
    try {
      const res = await command(r, "app.restart", { appId: r.appId, fullRestart: !!full, reason: "hub", pause: false });
      if (res && res.code && res.code !== 0) throw new Error(res.message || "reload failed: see the phone log");
      r.reloadedAt = Date.now();
      r.error = null;
    } catch (e) {
      r.error = e.message;
      throw e;
    } finally { r.step = ""; }
  }

  async function stop(name) {
    const r = runs.get(name);
    if (!r) return;
    r.status = "stopping";
    r.watcher?.close();
    for (const done of r.pending.values()) done(new Error("stopped"));
    await Promise.all([r.flutter, r.pds, r.setup].map((c) => stopProc(c)));
    await closeLink();
    if (discovery()) await adb("shell", "am", "force-stop", r.pkg).catch(() => {});
    runs.delete(name);
    savePids();
  }

  // ---------------------------------------------------------- the page's streams

  /** GET .../screen: PNG frames, each as a 4-byte big-endian length and the
   * PNG, for as long as the page reads. */
  async function screen(req, res, url) {
    await ensureEmulator();
    const w = Math.min(Number(url.searchParams.get("w")) || 540, emu.size.width);
    const h = Math.round((w * emu.size.height) / emu.size.width);
    res.writeHead(200, { "Content-Type": "application/octet-stream", "Cache-Control": "no-store", "X-Device-Size": `${emu.size.width}x${emu.size.height}` });
    const call = emu.client.screenshots({ width: w, height: h });
    res.on("close", () => call.stream.close());
    try {
      for await (const msg of call.messages) {
        const img = decode(msg)[4]?.[0];
        if (!img) continue;
        const head = Buffer.alloc(4);
        head.writeUInt32BE(img.length);
        if (!res.write(Buffer.concat([head, img]))) await new Promise((r) => res.once("drain", r));
        if (res.destroyed) break;
      }
    } catch (e) { log(`phone: screen: ${e.message}`); }
    res.end();
  }

  /** POST .../input: [{ t: "touch", x, y, down, id } | { t: "key", key, type }
   * | { t: "wheel", dx, dy }], x and y from 0 to 1 across the screen. */
  async function input(events) {
    if (emu.status !== "running") throw new Error("the emulator isn't running");
    if (!inputs || inputs.stream.closed || inputs.stream.destroyed) {
      inputs = emu.client.inputs();
      inputs.messages.next().catch(() => {}); // drains the (empty) answer
      inputs.stream.on("close", () => { inputs = null; });
    }
    const { width, height } = emu.size;
    for (const ev of Array.isArray(events) ? events.slice(0, 200) : []) {
      if (ev.t === "touch") inputs.send(touch([{ x: clamp(ev.x) * (width - 1), y: clamp(ev.y) * (height - 1), id: ev.id | 0, pressure: ev.down ? 1 : 0 }]));
      else if (ev.t === "key" && typeof ev.key === "string") inputs.send(key(ev.key.slice(0, 32), ["down", "up", "press"].includes(ev.type) ? ev.type : "press"));
      else if (ev.t === "wheel") inputs.send(wheel(ev.dx || 0, ev.dy || 0));
    }
  }

  /** GET .../audio: the emulator's sound, 16-bit little-endian stereo PCM at
   * 44.1 kHz, as it plays. */
  async function audio(req, res) {
    await ensureEmulator();
    res.writeHead(200, { "Content-Type": "application/octet-stream", "Cache-Control": "no-store" });
    const call = emu.client.audio(44100);
    res.on("close", () => call.stream.close());
    try {
      for await (const msg of call.messages) {
        const pcm = decode(msg)[3]?.[0];
        if (pcm?.length) res.write(pcm);
        if (res.destroyed) break;
      }
    } catch (e) { log(`phone: audio: ${e.message}`); }
    res.end();
  }

  // ---------------------------------------------------------- state

  function state(name) {
    const r = runs.get(name);
    const other = [...runs.entries()].find(([n, x]) => n !== name && ["starting", "running"].includes(x.status));
    return {
      emulator: { status: emu.status, step: emu.step || null, error: emu.error, serial: SERIAL },
      phone: r ? { status: r.status, step: r.step || null, error: r.error, connected: !!r.connected, reach: link.reach, pkg: r.pkg, reloadedAt: r.reloadedAt ?? null } : { status: "stopped", pkg: packageFor(name) },
      other: other ? other[0] : null,
    };
  }

  const pids = () => [emu.proc, ...[...runs.values()].flatMap((r) => [r.flutter, r.pds, r.setup])].filter((p) => p?.pid).map((p) => p.pid);

  return {
    state, start, stop, reload, setReach, screen, input, audio, pids,
    ensureEmulator: () => ensureEmulator(),
    stopEmulator,
    stopAll: stopEmulator,
    statusOf: (name) => runs.get(name)?.status ?? "stopped",
    logFile: (name, proc) => path.join(proc === "emulator" ? DIR : path.join(STATE, name), `${proc}.log`),
  };
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const clamp = (v) => Math.min(1, Math.max(0, Number(v) || 0));
