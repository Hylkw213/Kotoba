// Kotoba desktop launcher.
//
// Opening the app starts Kotoba's two native processes (the Kokoro engine
// and the api, which also serves the web app) and shows Kotoba in a
// window; closing the window stops them again, so nothing keeps running in
// the background. This file only manages those processes, a splash screen
// that reports progress/errors, and window lifecycle.
//
// Since ADR 0028 there's no Docker: the processes run from a Python
// runtime the bundled `uv` builds on first run (src/runtime.js), CPU or
// ROCm flavor (src/gpu.js), with the host's ffmpeg/espeak-ng/tesseract
// (src/hostdeps.js). src/procs.js owns the processes themselves.
//
// The app page is a *second* BrowserWindow with its own, separate preload
// (app-preload.js, not splash's preload.js), so the contextBridge API
// splash.html gets (retry/quit/status) can never reach the loaded Kotoba
// app, and vice versa (see createAppWindow).
const { app, BrowserWindow, ipcMain, dialog, shell, clipboard, protocol, session } = require("electron");
const path = require("node:path");
const fs = require("node:fs");
const os = require("node:os");

const { spawn } = require("node:child_process");

const gpuMod = require("./src/gpu");
const hostdepsMod = require("./src/hostdeps");
const pathsMod = require("./src/paths");
const procsMod = require("./src/procs");
const runMod = require("./src/run");
const runtimeMod = require("./src/runtime");
const schemeMod = require("./src/scheme");
const securityMod = require("./src/security");

// Lets users skip `--ozone-platform-hint=auto` on the command line; Electron
// on Wayland otherwise falls back to XWayland with blurry scaling.
app.commandLine.appendSwitch("ozone-platform-hint", "auto");

// kotoba://app is the app window's whole world (ADR 0030): the web build
// and a proxy to the api's unix socket, served by schemeMod.handleRequest.
// Must be registered before the app is ready.
protocol.registerSchemesAsPrivileged([
  { scheme: schemeMod.SCHEME, privileges: { standard: true, secure: true, supportFetchAPI: true, stream: true, corsEnabled: false } },
]);
// A dedicated persistent session for the app window, so the scheme handler
// and the "block everything else" rule apply to it and not to the splash.
const APP_PARTITION = "persist:kotoba-app";

// Window identity, so the taskbar/dock matches a window to the installed
// launcher entry. On Wayland Electron takes the app_id from package.json's
// desktopName (kotoba-audiobooks.desktop); on X11 it derives WM_CLASS from
// app.name, which is the productName "Kotoba" unless set here. Both use
// kotoba-audiobooks, matching electron-builder.yml's executableName and
// StartupWMClass (the AUR already has an unrelated "kotoba", see ADR 0027).
// userData is pinned first because its default path is also derived from
// app.name: it stays ~/.config/Kotoba, where it has always been.
const userDataDir = app.getPath("userData");
app.setName("kotoba-audiobooks");
app.setPath("userData", userDataDir);

const REPO_DIR = path.resolve(__dirname, "..", "..");
const APP_URL = schemeMod.APP_ORIGIN;
// Fresh secret per launch; see ADR 0029.
const TOKEN = securityMod.newToken();
const SPLASH_FILE_URL = securityMod.splashFileUrl(path.join(__dirname, "splash.html"));
// Unpackaged (npm start from the checkout) or KOTOBA_DEV=1 means "run this
// checkout's Python source and apps/web/dist" (see src/paths.js) -- the
// runtime venv itself is the same one a packaged build uses.
const DEV = !app.isPackaged || process.env.KOTOBA_DEV === "1";

let splashWin = null; // shows progress/errors; gets the preload bridge
let appWin = null; // shows the loaded Kotoba app; gets app-preload.js only
let procs = null; // the object src/procs.js's createProcs() returns, once started
let quitting = false;
// Filled in by start() once paths are known; read by the scheme handler.
let schemeCtx = null; // { socketPath, distDir }

// Registered once the app is ready, on the app window's session.
function setupAppSession() {
  const ses = session.fromPartition(APP_PARTITION);
  ses.protocol.handle(schemeMod.SCHEME, (request) => {
    if (!schemeCtx) return new Response("Kotoba is starting", { status: 503 });
    return schemeMod.handleRequest(request, { ...schemeCtx, token: TOKEN });
  });
  // The renderer may talk to nothing but its own scheme (plus blob:/data:
  // and DevTools): no http(s), no file:, no other origin.
  ses.webRequest.onBeforeRequest((details, callback) => {
    callback({ cancel: !securityMod.isAllowedRendererRequest(details.url, APP_URL) });
  });
  ses.setPermissionRequestHandler((_wc, _permission, callback) => callback(false));
  return ses;
}

function currentWindow() {
  if (appWin && !appWin.isDestroyed()) return appWin;
  if (splashWin && !splashWin.isDestroyed()) return splashWin;
  return null;
}

// Status updates only ever go to splash.html -- the loaded app has no
// listener for them (and no preload to receive them with).
function sendStatus(payload) {
  if (splashWin && !splashWin.isDestroyed()) {
    splashWin.webContents.send("kotoba:status", payload);
  }
}

function progress(text) {
  sendStatus({ phase: "progress", text });
}

// Quit is always offered alongside whatever's retryable, so a stuck error
// screen never leaves someone with no way out but to kill the process.
function fail(text, detail, opts = {}) {
  const buttons = [...(opts.buttons || [{ id: "retry", label: "Retry" }]), { id: "quit", label: "Quit" }];
  console.error(`[kotoba] error: ${text}${opts.command ? ` (fix: ${opts.command})` : ""}`);
  sendStatus({ phase: "error", text, detail: detail || "", command: opts.command, buttons });
}

// Best-effort distro detection for the "missing programs" screen (wording
// in src/hostdeps.js) -- an unreadable file is just an unknown distro.
function osRelease() {
  let text = "";
  try {
    text = fs.readFileSync("/etc/os-release", "utf8");
  } catch {
    // unknown distro: hostdeps.installCommand falls back to plain names
  }
  return hostdepsMod.parseOsRelease(text);
}

// The "Use CPU instead" choice from the GPU-permission screen, kept in
// ~/.config/Kotoba/settings.json.
function settingsFile() {
  return path.join(app.getPath("userData"), "settings.json");
}

function readSettings() {
  try {
    return JSON.parse(fs.readFileSync(settingsFile(), "utf8"));
  } catch {
    return {};
  }
}

function writeSettings(patch) {
  fs.mkdirSync(path.dirname(settingsFile()), { recursive: true });
  fs.writeFileSync(settingsFile(), JSON.stringify({ ...readSettings(), ...patch }, null, 2));
}

// Variables from the user's environment that would make the runtime's
// python pick up the wrong interpreter state.
function childBaseEnv() {
  const env = { ...process.env };
  for (const k of ["PYTHONHOME", "PYTHONSTARTUP", "VIRTUAL_ENV", "PYTHONNOUSERSITE"]) delete env[k];
  return env;
}

// Weights and data the api needs offline (it runs with HF_HUB_OFFLINE=1):
// wtpsplit's sentence model and NLTK's punkt_tab, the same two downloads
// apps/api/Dockerfile bakes into the image. Done once per models dir; bump
// the marker's version when this list changes. Kokoro's own weights are
// fetched by the engine on first use, as before.
const PREFETCH_MARKER = ".prefetched-v1";
const PREFETCH_PY =
  "import os, nltk; from wtpsplit_lite import SaT; SaT('sat-3l-sm'); " +
  "nltk.download('punkt_tab', download_dir=os.environ['NLTK_DATA'], quiet=True, raise_on_error=True)";

async function prefetch(python, modelsDir) {
  const marker = path.join(modelsDir, PREFETCH_MARKER);
  if (fs.existsSync(marker)) return;
  const result = await runMod.run(python, ["-c", PREFETCH_PY], {
    env: { HF_HOME: path.join(modelsDir, "hf"), NLTK_DATA: path.join(modelsDir, "nltk_data") },
  });
  if (result.code !== 0) {
    throw new Error(`Downloading the text-processing models failed (exit ${result.code}):\n${result.out.slice(-2000)}`);
  }
  fs.writeFileSync(marker, "");
}

// Last uv output line, trimmed for the splash. uv prints whole-line
// progress, so the latest line is the useful one.
function runtimeProgress(line) {
  const trimmed = line.trim();
  if (trimmed) progress(`Downloading Kotoba's runtime (first run only, several GB with an AMD GPU)…\n${trimmed}`);
}

function attachExternalLinkHandling(win) {
  // Anything that would open a new window (target=_blank, window.open)
  // goes to the system browser instead of a second Electron window.
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (securityMod.isSafeExternalUrl(url)) shell.openExternal(url);
    return { action: "deny" };
  });
  // Same for same-tab navigation away from our own pages (splash.html,
  // and once loaded, APP_URL) -- e.g. a docs link the web app opens itself.
  win.webContents.on("will-navigate", (event, url) => {
    if (securityMod.isOwnNavigation(url, { appUrl: APP_URL, splashFileUrl: SPLASH_FILE_URL })) return;
    event.preventDefault();
    if (securityMod.isSafeExternalUrl(url)) shell.openExternal(url);
  });
}

// `onLoad` runs once splash.html has loaded: start() on launch, or an
// error report after a crash (handleCrash).
function createSplashWindow({ onLoad = start, bounds = { width: 1280, height: 860 } } = {}) {
  splashWin = new BrowserWindow({
    ...bounds,
    minWidth: 720,
    minHeight: 480,
    title: "Kotoba",
    backgroundColor: "#111418",
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  attachExternalLinkHandling(splashWin);
  splashWin.loadFile(path.join(__dirname, "splash.html"));
  splashWin.webContents.once("did-finish-load", () => onLoad());
  splashWin.on("closed", () => {
    splashWin = null;
  });
}

// Created only once startup succeeds, sized to match the splash window it
// replaces. Its preload is app-preload.js -- a different, much smaller
// file than splash's preload.js -- so the served web app gets the folder
// picker and nothing else (no retry/quit/status).
function createAppWindow() {
  const bounds = splashWin && !splashWin.isDestroyed() ? splashWin.getBounds() : { width: 1280, height: 860 };
  appWin = new BrowserWindow({
    ...bounds,
    minWidth: 720,
    minHeight: 480,
    title: "Kotoba",
    backgroundColor: "#111418",
    autoHideMenuBar: true,
    show: false,
    webPreferences: {
      partition: APP_PARTITION,
      preload: path.join(__dirname, "app-preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  attachExternalLinkHandling(appWin);
  appWin.on("closed", () => {
    appWin = null;
  });
  return appWin;
}

// The whole host-deps -> runtime -> processes -> loadURL lifecycle. Re-run
// wholesale on retry: every step is cheap to re-check and re-verifying
// from the top avoids a matrix of "resume from step N" bugs for an
// uncommon path.
async function start() {
  try {
    if (procs) {
      // Retry after a crash or a failed start: stop whatever's left first.
      await procs.down();
      procs = null;
    }

    progress("Checking required programs…");
    const missing = await hostdepsMod.missing({ which: (n) => runMod.which(n), run: runMod.run });
    if (missing.length) {
      return fail(
        "Some programs Kotoba needs aren't installed",
        `Kotoba uses ffmpeg (audio), espeak-ng (pronunciation) and tesseract with English data (scanned PDFs). Missing: ${missing.join(", ")}.`,
        { command: hostdepsMod.installCommand(missing, osRelease()) },
      );
    }

    const gpuInfo = gpuMod.detectHost({ preferCpu: readSettings().preferCpu === true });
    if (gpuInfo.flavor === "rocm-no-access") {
      const help = gpuMod.permissionHelp();
      return fail("Kotoba can't use your AMD GPU yet", help.detail, {
        command: help.command,
        buttons: [
          { id: "retry", label: "Retry (after logging out and back in)" },
          { id: "use-cpu", label: "Use CPU instead" },
        ],
      });
    }

    const paths = pathsMod.resolvePaths({
      env: process.env,
      homeDir: os.homedir(),
      // Packaged: electron-builder.yml's extraResources put the Python
      // source, uv and the lock files under process.resourcesPath/resources.
      resourcesDir: path.join(process.resourcesPath, "resources"),
      dev: DEV,
      repoDir: REPO_DIR,
    });
    const notOwned = pathsMod.firstNotOwned([paths.dataDir, paths.modelsDir], process.getuid());
    if (notOwned) {
      const base = path.dirname(paths.dataDir);
      return fail(
        "Kotoba can't write to its own files",
        `${notOwned} belongs to another user. The Docker version of Kotoba ran as root and left files like this behind; the app now runs as you, so it needs them back.`,
        { command: `sudo chown -R ${os.userInfo().username}: ${base}` },
      );
    }
    let uv = paths.uv;
    if (DEV) {
      pathsMod.linkDevSource(paths.pythonPath, REPO_DIR);
      uv = await runMod.which("uv");
      if (!uv) return fail("uv isn't installed", "Dev mode uses the `uv` on PATH to build the Python runtime.", { command: "curl -LsSf https://astral.sh/uv/install.sh | sh" });
      if (!fs.existsSync(path.join(paths.staticDir, "index.html"))) {
        return fail("The web app isn't built", `Dev mode serves ${paths.staticDir}, which doesn't exist yet.`, {
          command: `cd ${path.join(REPO_DIR, "apps", "web")} && npm ci && npm run build`,
        });
      }
    }

    const runtime = runtimeMod.createRuntime({
      baseDir: paths.runtimeDir,
      flavor: gpuInfo.flavor,
      lockDir: paths.lockDir,
      uv,
      run: runMod.run,
    });
    if (!runtime.isReady()) {
      progress("Downloading Kotoba's runtime (first run only)…");
      await runtime.install(runtimeProgress);
      runtime.gc();
    }

    progress("Downloading text-processing models (first run only)…");
    await prefetch(runtime.python, paths.modelsDir);

    const p = procsMod.createProcs({
      specs: procsMod.processSpecs({
        python: runtime.python,
        apiSock: paths.apiSock,
        engineSock: paths.engineSock,
        pythonPath: paths.pythonPath,
        flavor: gpuInfo.flavor,
        dataDir: paths.dataDir,
        modelsDir: paths.modelsDir,
        staticDir: paths.staticDir,
        homeDir: os.homedir(),
        token: TOKEN,
        baseEnv: childBaseEnv(),
      }),
      apiSock: paths.apiSock,
      engineSock: paths.engineSock,
      venvDir: runtime.venvDir,
      logDir: paths.logDir,
      pidFile: paths.pidFile,
      spawn,
      onCrash: (name, code) => handleCrash(p, name, code),
    });

    progress("Checking for leftover processes…");
    if (await p.killStale()) console.log("[kotoba] stopped processes left over from a previous run");

    progress("Starting Kotoba…");
    procs = p;
    schemeCtx = { socketPath: paths.apiSock, distDir: paths.staticDir };
    p.up();

    progress("Waiting for Kotoba to answer…");
    if (!(await p.waitHealthy(120_000))) {
      return fail("Kotoba didn't start", p.logs());
    }

    const win = createAppWindow();
    // The HTTP cache (not storage/localStorage) can hold an index.html
    // from an older release -- the api only started sending no-cache for
    // it later -- and that would run the old UI against the new api.
    await win.webContents.session.clearCache();
    // The launch token is added by the scheme handler (src/scheme.js), not
    // by the page.
    await win.loadURL(APP_URL);
    win.show();
    if (splashWin && !splashWin.isDestroyed()) splashWin.destroy();
    console.log("[kotoba] ready");
  } catch (err) {
    // runtime.js and prefetch() throw with the command's own tail output
    // in the message already, which is exactly what "Show details" wants.
    fail("Something went wrong", err && err.message ? err.message : String(err));
  }
}

// A process died on its own. Before the app window is up, start() is
// already about to report it (waitHealthy returns false). Once it's up,
// swap the app window for the splash with the error and a Retry, since
// the web app would otherwise just stop working without saying why.
function handleCrash(p, name, code) {
  if (quitting || p !== procs) return;
  console.error(`[kotoba] ${name} exited unexpectedly (${code})`);
  if (!appWin || appWin.isDestroyed()) return;
  const detail = `The ${name === "api" ? "Kotoba server" : "speech engine"} stopped (exit ${code}).\n\n${p.logs()}`;
  // Splash first, so closing the app window never leaves zero windows
  // (which would quit the app).
  createSplashWindow({
    onLoad: () => fail("Kotoba stopped unexpectedly", detail),
    bounds: appWin.getBounds(),
  });
  appWin.destroy();
}

// Injects a full-page "Stopping…" overlay with executeJavaScript, which
// works whether the current page is splash.html or the loaded Kotoba app.
// Only visible for Quit/Ctrl-Q/signals: closing the window removes the
// window first, so there's nothing left to draw on.
function showStoppingOverlay() {
  const win = currentWindow();
  if (!win) return;
  const js = `
    (() => {
      const o = document.createElement("div");
      o.id = "kotoba-stopping-overlay";
      o.style.cssText = "position:fixed;inset:0;z-index:2147483647;display:flex;align-items:center;justify-content:center;background:#111418;color:#e8eaed;font:16px system-ui,-apple-system,sans-serif;";
      o.textContent = "Stopping Kotoba…";
      document.body.appendChild(o);
    })();
  `;
  win.webContents.executeJavaScript(js).catch(() => {});
}

// Stop the processes, then really quit. Runs once, however we got here
// (window close, Ctrl-Q, a signal, or the splash "Quit" button).
async function shutdown() {
  if (quitting) return;
  quitting = true;
  console.log("[kotoba] shutting down…");
  if (procs) {
    console.log("[kotoba] stopping processes…");
    showStoppingOverlay();
    try {
      await procs.down();
      console.log("[kotoba] processes stopped");
    } catch (err) {
      console.error("[kotoba] procs.down() failed:", err);
    }
  }
  app.exit(0);
}

ipcMain.on("kotoba:action", async (_event, id, payload) => {
  switch (id) {
    case "retry":
      start();
      break;
    case "use-cpu":
      writeSettings({ preferCpu: true });
      start();
      break;
    case "quit":
      shutdown();
      break;
    case "copy":
      if (typeof payload === "string") clipboard.writeText(payload);
      break;
  }
});

// Settings -> "Library folder path" in the web app, via app-preload.js.
// Only the loaded Kotoba app may call this (checked by origin, not just
// "some window we made" -- a compromised renderer is exactly who a
// filesystem dialog needs guarding against), and the choice is rejected
// unless it's inside $HOME: the api only accepts a library folder under
// HOST_HOME (apps/api/app/services/library_scan.py), which the app sets
// to $HOME (src/procs.js).
ipcMain.handle("kotoba:pick-folder", async (event, defaultPath) => {
  if (!securityMod.isAppUrl(event.sender.getURL(), APP_URL)) return null;

  const win = BrowserWindow.fromWebContents(event.sender) || undefined;
  const home = os.homedir();
  const startDir = typeof defaultPath === "string" && fs.existsSync(defaultPath) ? defaultPath : home;

  const result = await dialog.showOpenDialog(win, {
    title: "Choose your library folder",
    properties: ["openDirectory"],
    defaultPath: startDir,
  });
  if (result.canceled || !result.filePaths[0]) return null;

  const chosen = result.filePaths[0];
  const rel = path.relative(home, chosen);
  const insideHome = rel === "" || (!rel.startsWith("..") && !path.isAbsolute(rel));
  if (!insideHome) {
    await dialog.showMessageBox(win, {
      type: "error",
      message: "That folder is outside your home folder",
      detail: `Kotoba can only use folders inside ${home}, since that's where it looks for your library.`,
    });
    return null;
  }
  return chosen;
});

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => {
    const win = currentWindow();
    if (win) {
      if (win.isMinimized()) win.restore();
      win.focus();
    }
  });

  app.whenReady().then(() => {
    setupAppSession();
    createSplashWindow();
  });

  // Closing the window (or Ctrl/Cmd-Q, or Ctrl-C in the terminal) = stop
  // everything.
  app.on("window-all-closed", shutdown);
  app.on("before-quit", (e) => {
    if (!quitting) {
      e.preventDefault();
      shutdown();
    }
  });
  for (const sig of ["SIGINT", "SIGTERM", "SIGHUP"]) process.on(sig, shutdown);
}
