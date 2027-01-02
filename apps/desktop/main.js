// Kotoba desktop launcher.
//
// Opening the app starts Kotoba's native processes (the api, then the Kokoro
// engine) and shows Kotoba in a window; closing the window stops them again,
// so nothing keeps running in the background. This file only manages those
// processes, a screen that reports start errors (splash.html), and window
// lifecycle.
//
// Every start is a race to a readable book (ADR 0057): the api is started
// before Electron itself is ready, and the window opens without waiting for
// it. What the page asks the api meanwhile waits in the scheme handler.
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
const { app, BrowserWindow, ipcMain, dialog, shell, clipboard, protocol, session, net, nativeTheme } = require("electron");
const path = require("node:path");
const fs = require("node:fs");
const os = require("node:os");

const { spawn } = require("node:child_process");

// The log lines below go to whoever started the app. If that's gone (a closed
// terminal, another program that ended), writing fails, and without a handler
// that ends in Electron's "A JavaScript error occurred" instead of a shutdown.
for (const stream of [process.stdout, process.stderr]) stream.on("error", () => {});

const booksFolderMod = require("./src/booksfolder");
const devtoolsMod = require("./src/devtools");
const earlyApiMod = require("./src/earlyapi");
const endpointMod = require("./src/endpoint");
const gpuMod = require("./src/gpu");
const gpuSetupMod = require("./src/gpusetup");
const laterSetupMod = require("./src/latersetup");
const startPlanMod = require("./src/startplan");
const rocmpruneMod = require("./src/rocmprune");
const hostdepsMod = require("./src/hostdeps");
const openFilesMod = require("./src/openfiles");
const overlayMod = require("./src/overlay");
const pathsMod = require("./src/paths");
const procsMod = require("./src/procs");
const rendererLogMod = require("./src/rendererlog");
const enginesMod = require("./src/engines");
const { offeredModels } = require("./src/enginelist");
const runMod = require("./src/run");
const runtimeMod = require("./src/runtime");
const setupFailMod = require("./src/setupfailure");
const setupModelsMod = require("./src/setupmodels");
const startFailMod = require("./src/startfailure");
const schemeMod = require("./src/scheme");
const securityMod = require("./src/security");
const themeMod = require("./src/theme");
const settingsFileMod = require("./src/settingsfile");
const pageCrashMod = require("./src/pagecrash");
const relaunchMod = require("./src/relaunch");
const updatesMod = require("./src/updates");
const updateInstallMod = require("./src/updateinstall");
const versionsMod = require("./src/versions");
const { PhoneService, parseExtraHosts, afterApiDelete } = require("./src/phone");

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

// Windows (ADR 0037): loopback ports instead of unix sockets, winget for
// the host programs, CPU only. The taskbar groups windows by this id; it
// must match electron-builder.yml's appId (the installer's shortcuts).
const WIN = process.platform === "win32";
if (WIN) app.setAppUserModelId("io.kotoba.desktop");

// The api the launcher started along with this process, if it did.
let earlyApi = earlyApiMod.fromLauncher(process.env);

const REPO_DIR = path.resolve(__dirname, "..", "..");
const APP_URL = schemeMod.APP_ORIGIN;
// Fresh secret per launch; see ADR 0029.
const TOKEN = securityMod.newToken();
const SPLASH_FILE_URL = securityMod.splashFileUrl(path.join(__dirname, "splash.html"));
// Unpackaged (npm start from the checkout) or KOTOBA_DEV=1 means "run this
// checkout's Python source and apps/web/dist" (see src/paths.js) -- the
// runtime venv itself is the same one a packaged build uses.
const DEV = !app.isPackaged || process.env.KOTOBA_DEV === "1";
// Dev mode with a Vite dev server (`just dev-app`, KOTOBA_DEV_VITE=<origin>):
// the window gets the web app from Vite (hot reload) instead of apps/web/dist,
// and the api runs under uvicorn --reload.
const DEV_SERVER = DEV ? process.env.KOTOBA_DEV_VITE || null : null;
// DevTools: dev, or KOTOBA_DEVTOOLS=1 on a release build (src/devtools.js).
const DEVTOOLS = devtoolsMod.devToolsAllowed({ dev: DEV, env: process.env });

// renderer.log in the same logs dir as api.log/engine.log (same base as
// src/paths.js). Created lazily so the splash window, which exists before
// start() resolves paths, is covered too.
let rendererLog = null;
function logRenderer(win, label) {
  try {
    if (!rendererLog) {
      rendererLog = rendererLogMod.createRendererLog({ fs, logDir: pathsMod.logDir({ env: process.env, homeDir: os.homedir() }) });
    }
    rendererLog.attach(win.webContents, label);
  } catch {}
}

let splashWin = null; // shows progress/errors; gets the preload bridge
let appWin = null; // shows the loaded Kotoba app; gets app-preload.js only
let engines = null; // src/engines.js: runs the engine processes the api asks for
let procs = null; // the object src/procs.js's createProcs() returns, once started
let quitting = false;
// Resolves once Electron is ready and the app window's session is set up:
// no window before that, though start() is already on its way.
let electronReady = Promise.resolve();
// The api answered: from then on a process that dies is handleCrash()'s,
// before that start() reports it.
let apiAnswered = false;
// "Open with > Kotoba" (src/openfiles.js): this launch's own arguments, and
// what the window still has to be told (it fetches that: it may be loading).
const OWN_ARGS = openFilesMod.appArgs(process.argv, { appPath: process.defaultApp ? app.getAppPath() : null });
let openedFiles = { docId: null, changed: false };
let overlay = null; // src/overlay.js writer for the screen-overlay file, once paths are known
// Filled in by start() once paths are known; read by the scheme handler.
let schemeCtx = null; // { socketPath, distDir, coverCache, apiReady }
// The phone companion service (src/phone/, ADR 0032): the desktop never
// listens, it dials out to paired phones. Started once the api socket is
// known and runs until the app quits.
let phone = null;
let updates = null; // src/updates.js: "Check for updates", weekly only if turned on (ADR 0039)
let updateInstaller = null; // src/updateinstall.js: "Install", only on a click (ADR 0047)
let restartIntoInstaller = false; // Windows: "Restart to update" was pressed
let activeFlavor = null; // the runtime flavor this launch runs on (src/gpu.js), once detected
// A first run, or an update that needs other packages (ADR 0058). The window is
// open from the start. setupMode is true until the api answers: what takes time
// then is the small runtime for reading (on Windows: all of it). The voice and
// the text models come after that, behind the window in use (`laterSetup`).
// The page says how both go (SetupNotice.tsx; SetupDialog.tsx for what stops
// it) and reads it through app-preload.js: `setupStatus`, "kotoba:setup:status".
let setupMode = false;
let setupStatus = /** @type {Record<string, any>} */ ({ phase: "ready" });
let laterSetup = null; // src/latersetup.js
// Programs of the system that aren't there (src/hostdeps.js), for the page.
let programsNotice = null;
// Whether there is a library already (`library` in its status): then the page
// mustn't ask for one. And whether Kotoba ever worked here (`returning`): the
// first start makes the library's file before the voice is there, so one that
// was cut off has that too.
let hadLibrary = false;
let returning = false;
let lastStatus = { phase: "progress", text: "Starting…" };
let setupAbort = null; // AbortController for the resumable downloads (src/wheels.js)
let gpuSetup = null; // offers and installs the graphics card's runtime while this launch runs on the CPU (src/gpusetup.js)
let offerGpu = true; // not in the minutes after a new user's setup
let fallbackFrom = null; // the GPU flavor picked in Settings but not found (running on CPU instead)
// Where this start's setup puts the runtime and what it needs there, for
// the failure screen's "needs about N GB free in <folder>" (#253).
let setupWhere = {};

// Registered once the app is ready, on the app window's session.
function setupAppSession() {
  const ses = session.fromPartition(APP_PARTITION);
  ses.protocol.handle(schemeMod.SCHEME, (request) => {
    if (!schemeCtx) return new Response("Kotoba is starting", { status: 503 });
    const res = schemeMod.handleRequest(request, { ...schemeCtx, token: TOKEN, devServer: DEV_SERVER });
    if (request.method !== "DELETE") return res;
    return Promise.resolve(res).then((r) => {
      if (phone && r && r.ok) afterApiDelete(phone, request.url);
      return r;
    });
  });
  // The renderer may talk to nothing but its own scheme (plus blob:/data:
  // and DevTools): no http(s), no file:, no other origin.
  ses.webRequest.onBeforeRequest((details, callback) => {
    callback({ cancel: !securityMod.isAllowedRendererRequest(details.url, APP_URL, { devServer: DEV_SERVER }) });
  });
  ses.setPermissionRequestHandler((_wc, _permission, callback) => callback(false));
  // Chromium's spell checker fetches its dictionaries from Google by itself,
  // past the rule above, unless it has no language: turning it off doesn't stop
  // that. Kotoba doesn't go online on its own (ADR 0039).
  for (const s of [session.defaultSession, ses]) s.setSpellCheckerLanguages([]);
  return ses;
}

function currentWindow() {
  if (appWin && !appWin.isDestroyed()) return appWin;
  if (splashWin && !splashWin.isDestroyed()) return splashWin;
  return null;
}

// Status updates go to splash.html (showErrorWindow sends the last one when it
// has loaded), or during first-run setup to the app window's setup popup
// (which also asks for lastStatus when it mounts).
function sendStatus(payload) {
  lastStatus = payload;
  if (splashWin && !splashWin.isDestroyed()) {
    splashWin.webContents.send("kotoba:status", payload);
  }
  if (setupMode) sendSetup({ ...payload, stage: "opening", ...(WIN ? { blocking: true } : {}) });
}

// `stage`: "opening" (no book can be opened yet) or "voice".
function sendSetup(status) {
  setupStatus = { ...status, ...(hadLibrary ? { library: true } : {}), ...(returning ? { returning: true } : {}), ...(programsNotice ? { programs: programsNotice } : {}) };
  if (appWin && !appWin.isDestroyed()) appWin.webContents.send("kotoba:setup:status", setupStatus);
}

// `extra`: { fraction (0..1, or null for "no idea"), detail, resumed } for
// the setup popup; splash.html shows only the text.
function progress(text, extra = {}) {
  sendStatus({ phase: "progress", text, fraction: null, detail: "", ...extra });
}

// Quit is always offered alongside whatever's retryable, so a stuck error
// screen never leaves someone with no way out but to kill the process.
// The start-error screen (splash.html), for any problem at start: `text` is
// its title. `detail` is the plain-words advice, optionally followed by a
// blank line and a log that is folded away. Or give them separately:
// `opts.advice` (shown) and `opts.details` (folded under "Show details").
// `opts.command` is a command to copy, `opts.buttons` the buttons before Quit
// (default: Retry).
function fail(text, detail, opts = {}) {
  const buttons = [...(opts.buttons || [{ id: "retry", label: "Retry" }]), { id: "quit", label: "Quit" }];
  console.error(`[kotoba] error: ${text}${opts.command ? ` (fix: ${opts.command})` : ""}`);
  const status = {
    phase: "error",
    text,
    detail: detail || "",
    advice: opts.advice,
    details: opts.details,
    command: opts.command,
    programs: opts.programs,
    buttons,
  };
  sendStatus(status);
  if (!setupMode && !splashWin) void showErrorWindow(status);
}

// The start-error screen in place of the app window, which opens before it is
// known whether the start works out.
async function showErrorWindow(status) {
  await electronReady;
  if (quitting || splashWin) return;
  const early = appWin && !appWin.isDestroyed() ? appWin : null;
  // Before the other one goes: no windows at all would quit the app.
  createSplashWindow({ onLoad: () => sendStatus(lastStatus.phase === "error" ? lastStatus : status), ...(early ? { bounds: early.getBounds() } : {}) });
  if (early) early.destroy();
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

// Desktop-only settings, kept in ~/.config/Kotoba/settings.json:
// `computeDevice` (auto/cpu/rocm/cuda, Settings -> "Speech engine runs on"
// and the splash's "Use CPU instead"; src/gpu.js). Older versions wrote
// `preferCpu: true` for the latter, still read as "cpu".
function settingsFile() {
  return path.join(app.getPath("userData"), "settings.json");
}

function readSettings() {
  return settingsFileMod.readSettingsFile(settingsFile());
}

function writeSettings(patch) {
  settingsFileMod.writeSettingsFile(settingsFile(), { ...readSettings(), ...patch });
}

// Light or dark (Settings -> "Appearance", src/theme.js).
const theme = themeMod.createTheme({ nativeTheme, readSettings, writeSettings });

// Variables from the user's environment that would make the runtime's
// python pick up the wrong interpreter state.
// PATH also gets the host programs' install dirs (src/hostdeps.js; only
// adds anything on Windows), where the api and engine look for ffmpeg,
// espeak-ng and tesseract. Windows: refreshed from the registry by each
// start() (currentRegistryPath), so programs installed while the app was
// open are found on Retry.
// Windows: the installer's own ffmpeg/espeak-ng/tesseract (src/hostdeps.js
// bundledTools), set by start(); null elsewhere and in dev mode.
let currentRegistryPath = "";
let bundledTools = null;
function childBaseEnv() {
  const env = { ...process.env };
  // KOTOBA_ALLOW_NEWER_SCHEMA only ever comes from settings.json (a forced
  // downgrade, #317), never from the shell that started the app.
  for (const k of ["PYTHONHOME", "PYTHONSTARTUP", "VIRTUAL_ENV", "PYTHONNOUSERSITE", "KOTOBA_ALLOW_NEWER_SCHEMA"]) delete env[k];
  const hostPath = hostdepsMod.hostPath(process.env, process.platform, currentRegistryPath, bundledTools ? bundledTools.dirs : []);
  // Windows spells it "Path"; a copied env object is case-sensitive, so
  // drop every spelling before setting one (likewise for the tools' vars).
  const drop = new Set(["PATH", ...Object.keys(bundledTools ? bundledTools.env : {})]);
  for (const k of Object.keys(env)) if (drop.has(k.toUpperCase())) delete env[k];
  env.PATH = hostPath;
  if (bundledTools) Object.assign(env, bundledTools.env);
  return env;
}

// Weights and data the api needs offline (it runs with HF_HUB_OFFLINE=1):
// wtpsplit's sentence model and NLTK's punkt_tab, the same two downloads
// apps/api/Dockerfile bakes into the image. Done once per models dir; bump
// the marker's version when this list changes. Kokoro's own weights are
// fetched by the engine on first use, as before.
//
// SSL_CERT_FILE: NLTK downloads with urllib, which on Windows trusts only
// the Windows root store -- and a fresh Windows fills that on demand, when
// something (Edge, say) first meets a site, so its GitHub root can be
// missing ("CERTIFICATE_VERIFY_FAILED"; found in a fresh Windows VM).
// Python's default context also loads SSL_CERT_FILE, so pointing it at
// certifi's bundle (already in the runtime: Hugging Face's downloads use
// it) adds those roots to Windows' own. Elsewhere it's the same CA set.
//
// nltk.downloader.urlopen: NLTK's own refuses a web proxy, and a name that
// resolves to a private address, as every name does with the fake-IP DNS of
// some VPNs (198.18.x.x). That protects a server that fetches addresses
// strangers give it. This one is fixed, and https checks who answers.
const PREFETCH_MARKER = ".prefetched-v1";
const PREFETCH_PY =
  "import os, certifi; os.environ.setdefault('SSL_CERT_FILE', certifi.where()); " +
  "import nltk.downloader, urllib.request; nltk.downloader.urlopen = urllib.request.urlopen; " +
  "from wtpsplit_lite import SaT; SaT('sat-3l-sm'); " +
  "nltk.download('punkt_tab', download_dir=os.environ['NLTK_DATA'], quiet=True, raise_on_error=True)";

function prefetchDone(modelsDir) {
  return fs.existsSync(path.join(modelsDir, PREFETCH_MARKER));
}

// huggingface_hub resumes its own `.incomplete` files, so an interrupted
// prefetch continues too.
async function prefetch(python, modelsDir, signal = undefined) {
  const marker = path.join(modelsDir, PREFETCH_MARKER);
  if (fs.existsSync(marker)) return;
  const result = await runMod.run(python, ["-c", PREFETCH_PY], {
    signal,
    // Plain HTTP: as fast for one file, and the file on disk grows steadily
    // (src/setupmodels.js reads the progress off it), which Xet's doesn't.
    env: { HF_HOME: path.join(modelsDir, "hf"), NLTK_DATA: path.join(modelsDir, "nltk_data"), HF_HUB_DISABLE_XET: "1" },
  });
  if (result.code !== 0) {
    throw new Error(`Downloading the text-processing models failed (exit ${result.code}):\n${result.out.slice(-6000)}`);
  }
  fs.writeFileSync(marker, "");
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

// The error screen; after Retry it shows how the start goes. `onLoad` runs
// once splash.html has loaded.
/** @param {{ onLoad: () => unknown, bounds?: Partial<Electron.Rectangle> }} options */
function createSplashWindow({ onLoad, bounds = { width: 1280, height: 860 } }) {
  splashWin = new BrowserWindow({
    ...bounds,
    minWidth: 720,
    minHeight: 480,
    title: "Kotoba",
    backgroundColor: theme.background("splash"),
    autoHideMenuBar: true,
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      devTools: DEVTOOLS,
    },
  });
  logRenderer(splashWin, "splash");
  attachExternalLinkHandling(splashWin);
  splashWin.loadFile(path.join(__dirname, "splash.html"));
  splashWin.webContents.once("did-finish-load", () => onLoad());
  splashWin.on("closed", () => {
    splashWin = null;
  });
}

// Opens at once, empty in the page's own background, unless there is a splash
// window (Retry) or a page to load first (setup): then it is `show`n later, in
// the same place. Its preload is app-preload.js -- a different, much smaller
// file than splash's preload.js -- so the served web app gets the folder
// picker and nothing else (no retry/quit/status).
function createAppWindow({ show = false } = {}) {
  const bounds = splashWin && !splashWin.isDestroyed() ? splashWin.getBounds() : { width: 1280, height: 860 };
  appWin = new BrowserWindow({
    ...bounds,
    minWidth: 720,
    minHeight: 480,
    title: "Kotoba",
    backgroundColor: theme.background("app"),
    autoHideMenuBar: true,
    show,
    webPreferences: {
      partition: APP_PARTITION,
      preload: path.join(__dirname, "app-preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      devTools: DEVTOOLS,
    },
  });
  logRenderer(appWin, "app");
  const win = appWin;
  pageCrashMod.reloadAfterCrash(win, {
    quitting: () => quitting,
    died: () => overlay?.hide(),
    ask: async () => {
      const { response } = await dialog.showMessageBox(win, {
        type: "error",
        title: "Kotoba",
        message: "Kotoba's window stopped working again",
        detail: "Your books and your place in them are safe.",
        buttons: ["Reload", "Quit"],
        cancelId: 1,
      });
      return response === 0;
    },
    quit: () => app.quit(),
  });
  attachExternalLinkHandling(appWin);
  appWin.on("closed", () => {
    appWin = null;
  });
  return appWin;
}

// First run (or one that was closed halfway through setup): show the app
// right away. The web build is served from disk, so the page loads before any
// Python exists. Returns false if the window couldn't be shown (fail() was called
// or the app is quitting).
async function openAppForSetup(ctx) {
  if (DEV_SERVER && !(await waitForDevServer(DEV_SERVER, 30_000))) {
    if (quitting) return false;
    fail("The Vite dev server isn't answering", `Nothing answered at ${DEV_SERVER} within 30 s. Start it with \`cd apps/web && npm run dev\` (or use \`just dev-app\`).`);
    return false;
  }
  await electronReady;
  if (quitting) return false;
  schemeCtx = ctx;
  setupMode = true;
  const win = createAppWindow();
  await win.webContents.session.clearCache();
  if (quitting) return false;
  await win.loadURL(APP_URL);
  if (quitting || win.isDestroyed()) return false;
  win.show();
  if (splashWin && !splashWin.isDestroyed()) splashWin.destroy();
  return true;
}

// Polls GET <origin>/ until Vite answers (any HTTP status), so the first
// load isn't a blank page.
async function waitForDevServer(origin, timeoutMs) {
  const until = Date.now() + timeoutMs;
  while (Date.now() < until) {
    try {
      await fetch(`${origin}/`, { signal: AbortSignal.timeout(2000) });
      return true;
    } catch {
      await new Promise((r) => setTimeout(r, 500));
    }
  }
  return false;
}

// The host programs that aren't there (src/hostdeps.js missing()). Looks
// again from scratch each time, so it sees what was installed since.
async function findMissingPrograms() {
  if (WIN) currentRegistryPath = await hostdepsMod.registryPath({ run: runMod.run, env: process.env });
  bundledTools = DEV ? null : hostdepsMod.bundledTools(path.join(process.resourcesPath, "resources"));
  const hostPath = hostdepsMod.hostPath(process.env, process.platform, currentRegistryPath, bundledTools ? bundledTools.dirs : []);
  return hostdepsMod.missing({
    which: (n) => runMod.which(n, hostPath),
    run: runMod.run,
    env: bundledTools ? bundledTools.env : undefined,
  });
}

// While the "missing programs" screen is up: start again as soon as
// something on the list has been installed, without waiting for the button.
let missingTimer = null;
// The same with the window in use: only the notice changes. The api and the
// voice look for these programs each time they need one.
function noticeMissingPrograms(missing) {
  clearTimeout(missingTimer);
  const report = missing.length ? hostdepsMod.missingReport(missing, { osRelease: osRelease() }) : null;
  const next = report && { text: report.text, detail: report.detail, command: report.command };
  if (JSON.stringify(next) !== JSON.stringify(setupStatus.programs ?? null)) {
    programsNotice = next;
    const { programs: _before, ...status } = setupStatus;
    sendSetup(status);
  }
  if (!missing.length) return;
  missingTimer = setTimeout(async () => {
    const now = await findMissingPrograms().catch(() => missing);
    if (!quitting && !starting) noticeMissingPrograms(now);
  }, 10_000);
}
function watchMissingPrograms(before) {
  clearTimeout(missingTimer);
  missingTimer = setTimeout(async () => {
    if (quitting || starting) return;
    const now = await findMissingPrograms().catch(() => before);
    if (quitting || starting) return;
    if (now.join() === before.join()) watchMissingPrograms(before);
    else start();
  }, 3000);
}

// The runtime of a graphics card, to install next to the CPU's.
function gpuRuntime(paths, uv, flavor, signal = undefined) {
  return runtimeMod.createRuntime({
    baseDir: paths.runtimeDir,
    flavor,
    lockDir: paths.lockDir,
    uv,
    run: (cmd, args, options) => runMod.run(cmd, args, { ...options, signal }),
    gpuTargets: flavor === "rocm" ? rocmpruneMod.detectTargets() : [],
    stopLeftovers: null, // what runs from this folder now is Kotoba itself
  });
}

// Opens the app window on the web app, and resolves once that is loaded (null
// when it couldn't be: quitting, or no Vite server in dev mode).
async function openAppWindow() {
  await electronReady;
  if (quitting) return null;
  const win = createAppWindow({ show: !splashWin });
  if (DEV_SERVER && !(await waitForDevServer(DEV_SERVER, 30_000))) {
    if (!quitting) fail("The Vite dev server isn't answering", `Nothing answered at ${DEV_SERVER} within 30 s. Start it with \`cd apps/web && npm run dev\` (or use \`just dev-app\`).`);
    return null;
  }
  if (quitting || win.isDestroyed()) return null;
  // Nothing of kotoba:// is in Chromium's HTTP cache, so there is no old page
  // to clear out first. The launch token is added by the scheme handler
  // (src/scheme.js), not by the page.
  await win.loadURL(APP_URL);
  return win.isDestroyed() ? null : win;
}

// The whole host-deps -> runtime -> processes -> window lifecycle. Re-run
// wholesale on retry: every step is cheap to re-check and re-verifying
// from the top avoids a matrix of "resume from step N" bugs for an
// uncommon path.
let letWaitingThrough = () => {}; // the open page's requests, during setup
let starting = false; // start() in flight: a second one would orphan the first's processes
async function start() {
  if (starting) {
    console.log("[kotoba] start() already in progress; ignoring");
    return;
  }
  starting = true;
  apiAnswered = false;
  clearTimeout(missingTimer);
  openFiles.notReady();
  // Shutdown can land during any await below; every await is followed by
  // this check so a quitting app never builds windows or reports errors.
  const bail = () => quitting;
  try {
    // A hidden window left over from an earlier attempt that failed. (A
    // visible one is the setup popup's window: Retry keeps using it.)
    if (appWin && !appWin.isDestroyed() && !appWin.isVisible()) appWin.destroy();
    if (laterSetup) {
      await laterSetup.stop();
      laterSetup = null;
      setupStatus = { phase: "ready" };
      if (bail()) return;
    }
    if (procs) {
      // Retry after a crash or a failed start: stop whatever's left first.
      if (engines) engines.stop();
      await procs.down();
      procs = null;
      if (bail()) return;
    }

    // Windows' search path comes out of this check, so there it goes first. Any
    // other start has its window and its api first: tesseract takes a moment to
    // say which languages it has, and books can be read without any of them.
    progress("Checking required programs…");
    const programsMissing = async () => {
      const missing = await findMissingPrograms();
      if (bail() || !missing.length) return false;
      const report = hostdepsMod.missingReport(missing, { osRelease: osRelease() });
      fail(report.text, report.detail, { ...report, buttons: [{ id: "retry", label: "Check again" }] });
      watchMissingPrograms(missing);
      return true;
    };
    if (WIN && (await programsMissing())) return;
    if (bail()) return;

    /** @type {(value?: unknown) => void} */
    let letRequestsThrough = () => {};
    let paths;
    try {
      paths = pathsMod.resolvePaths({
        env: process.env,
        homeDir: os.homedir(),
        // Packaged: electron-builder.yml's extraResources put the Python
        // source, uv and the lock files under process.resourcesPath/resources.
        resourcesDir: path.join(process.resourcesPath, "resources"),
        dev: DEV,
        repoDir: REPO_DIR,
      });
    } catch (err) {
      const problem = pathsMod.cantMakeProblem(err);
      if (!problem) throw err;
      return fail(problem.text, "", problem);
    }
    if (!setupMode) {
      hadLibrary = fs.existsSync(path.join(paths.dataDir, "app.sqlite"));
      returning = hadLibrary && runtimeMod.hasRuntime(paths.runtimeDir);
    }
    // A new user starts on the CPU, whatever the computer has (src/gpusetup.js).
    const onCpu = gpuSetupMod.firstStartOnCpu({
      settings: readSettings(),
      hadLibrary,
      hadRuntime: runtimeMod.hasRuntime(paths.runtimeDir),
      flavor: gpuMod.detectHost().flavor,
      env: process.env,
    });
    if (onCpu) {
      try {
        writeSettings(onCpu);
      } catch (err) {
        // Not a reason not to open: this start is on the CPU all the same.
        console.warn(`[kotoba] couldn't save the settings: ${err.message}`);
      }
      offerGpu = false;
    }
    const gpuInfo = gpuMod.detectHost({ choice: gpuMod.choiceFromSettings({ ...readSettings(), ...onCpu }) });
    fallbackFrom = gpuInfo.fallbackFrom || null;
    if (fallbackFrom) console.log(`[kotoba] no ${fallbackFrom} GPU found; running on the CPU`);
    // What the card needs of the user first: the CPU does the work until then,
    // and the page says so (GpuBanner.tsx).
    const cardHelp = (flavor) =>
      flavor === "rocm-no-access" ? gpuMod.permissionHelp() : flavor === "rocm" ? gpuMod.missingCxxHeaders({ osRelease: osRelease() }) : null;

    overlay = overlayMod.createOverlay({ dir: paths.socketDir, fs });
    if (fs.existsSync(overlay.file)) overlay.hide(); // what a Kotoba that was killed left there
    // Linux only: the Docker version never ran on Windows (and Windows has
    // no getuid).
    // Folders Kotoba can't write to: owned by another user, read-only, or
    // a mode without write (#244). The api would start as if all were well.
    // Every file is looked at until that was fine once: with many books it
    // takes long, and only the Docker version left such files.
    const allOwned = readSettings().filesOwned === paths.dataDir;
    const problem = pathsMod.folderProblem([paths.dataDir, paths.modelsDir], {
      uid: WIN ? null : process.getuid(),
      user: os.userInfo().username,
      deep: !allOwned,
    });
    if (problem) return fail(problem.text, "", problem);
    if (!WIN && !allOwned) {
      try {
        writeSettings({ filesOwned: paths.dataDir });
      } catch (err) {
        console.warn(`[kotoba] couldn't save the settings: ${err.message}`);
      }
    }
    let uv = paths.uv;
    if (DEV) {
      pathsMod.linkDevSource(paths.pythonPath, REPO_DIR);
      uv = await runMod.which("uv");
      if (bail()) return;
      if (!uv) {
        return fail("uv isn't installed", "Dev mode uses the `uv` on PATH to build the Python runtime.", {
          command: WIN ? "winget install -e --id astral-sh.uv" : "curl -LsSf https://astral.sh/uv/install.sh | sh",
        });
      }
      if (!DEV_SERVER && !fs.existsSync(path.join(paths.staticDir, "index.html"))) {
        return fail("The web app isn't built", `Dev mode serves ${paths.staticDir}, which doesn't exist yet.`, {
          command: `cd ${path.join(REPO_DIR, "apps", "web")} && npm ci && npm run build`,
        });
      }
    }

    const makeRuntime = (flavor, signal = undefined) =>
      runtimeMod.createRuntime({
        baseDir: paths.runtimeDir,
        flavor,
        lockDir: paths.lockDir,
        uv,
        run: signal ? (cmd, args, options) => runMod.run(cmd, args, { ...options, signal }) : runMod.run,
        vcRuntimeDir: bundledTools ? bundledTools.vcRuntime : null,
        gpuTargets: flavor === "rocm" ? rocmpruneMod.detectTargets() : [],
      });
    const plan = startPlanMod.planStart({
      wanted: gpuInfo.flavor,
      blocked: !!cardHelp(gpuInfo.flavor),
      ready: (flavor) => makeRuntime(flavor).isReady(),
      modelsReady: prefetchDone(paths.modelsDir),
      forced: !!process.env.KOTOBA_FLAVOR,
      reload: !!DEV_SERVER,
    });
    const { flavor, needRuntime, needModels, behindWindow } = plan;
    activeFlavor = flavor;
    const runtime = makeRuntime(flavor);
    // What the api runs from: the whole runtime, or until that is there the few
    // packages that opening books takes.
    const reader = needRuntime && behindWindow ? makeRuntime("reader") : null;
    const apiRuntime = reader ?? runtime;
    // The card picked in Settings, or the one that is found.
    const cardFlavor = () => {
      const choice = gpuMod.choiceFromSettings(readSettings());
      return gpuMod.detectHost({ choice: choice === "cpu" ? "auto" : choice }).flavor;
    };
    if (flavor !== "cpu") gpuSetup = null;
    if (!gpuSetup && flavor === "cpu" && !process.env.KOTOBA_FLAVOR) {
      gpuSetup = gpuSetupMod.createGpuSetup({
        detect: cardFlavor,
        help: cardHelp,
        createRuntime: (f, signal) => gpuRuntime(paths, uv, f, signal),
        readSettings,
        writeSettings,
        explain: (err) => setupFailMod.setupFailScreen(err, { dir: paths.runtimeDir }).advice,
        onChange: (state) => {
          if (appWin && !appWin.isDestroyed()) appWin.webContents.send("kotoba:compute:gpu", state && gpuState());
        },
        log: (m) => console.log(`[kotoba] ${m}`),
      });
    }
    if (plan.cardLater) {
      console.log(`[kotoba] the graphics card (${gpuInfo.flavor}) isn't ready to use; running on the CPU until it is`);
      // Before gc() below, which keeps what was downloaded for it.
      try {
        if (!cardHelp(gpuInfo.flavor)) writeSettings({ gpuDownload: gpuInfo.flavor });
      } catch (err) {
        console.warn(`[kotoba] couldn't save the settings: ${err.message}`);
      }
    }
    // Resolves once the api answers. The page may ask for its books before.
    const answering = new Promise((resolve) => (letRequestsThrough = resolve));
    const coverCache = schemeMod.createCoverCache({ dir: pathsMod.coverCacheDir({ env: process.env, homeDir: os.homedir() }) });
    setupWhere = needRuntime ? { dir: paths.runtimeDir, needBytes: runtime.setupBytes } : { dir: paths.runtimeDir };
    if (needRuntime || needModels) {
      if (!returning) offerGpu = false; // also when setup was cut off before
      if (!setupMode) {
        // On Windows the api has no address yet: /api/* answers 503 until then.
        const ctx = WIN
          ? { socketPath: null, distDir: paths.staticDir, coverCache: null }
          : { socketPath: paths.apiSock, distDir: paths.staticDir, coverCache, apiReady: answering };
        if (!(await openAppForSetup(ctx))) return;
      } else if (!WIN) {
        // Retry: the requests of the page that is open wait for the start before
        // this one, which let nothing through.
        const before = letWaitingThrough;
        void answering.then(() => before());
      }
      letWaitingThrough = letRequestsThrough;
    }
    // Without any network, say so now: uv keeps trying for 45 seconds.
    const online = () => {
      if (!net.isOnline()) throw Object.assign(new Error("This computer isn't connected to a network."), { code: "ENETUNREACH" });
    };
    let readerIsNew = false;
    if (reader && !reader.isReady()) {
      setupWhere = { dir: paths.runtimeDir, needBytes: reader.setupBytes };
      online();
      progress("Getting ready to download…", { fraction: 0 });
      setupAbort = new AbortController();
      readerIsNew = !fs.existsSync(path.join(paths.runtimeDir, "cache"));
      await reader.install({ signal: setupAbort.signal, onProgress: ({ text, ...p }) => progress(text, p) });
      setupAbort = null;
      if (bail()) return;
    }
    // The rest of what is needed: one bar over both, by what each downloads.
    const installRest = async ({ signal, onProgress }) => {
      const rt = makeRuntime(flavor, signal);
      let share = 0;
      let resumed = false;
      setupWhere = needRuntime ? { dir: paths.runtimeDir, needBytes: rt.setupBytes } : { dir: paths.runtimeDir };
      online();
      if (needRuntime && !rt.isReady()) {
        await rt.install({
          signal,
          afterBytes: needModels ? setupModelsMod.MODELS_BYTES : 0,
          afterReader: readerIsNew,
          onProgress: (p) => {
            share = p.fraction;
            resumed = p.resumed;
            onProgress(p);
          },
        });
      }
      if (signal.aborted) return;
      if (needModels) {
        await setupModelsMod.trackModels({
          modelsDir: paths.modelsDir,
          download: () => prefetch(rt.python, paths.modelsDir, signal),
          from: share,
          resumed,
          onProgress,
        });
      }
    };
    if ((needRuntime || needModels) && !behindWindow) {
      progress("Getting ready to download…", { fraction: 0 });
      setupAbort = new AbortController();
      await installRest({ signal: setupAbort.signal, onProgress: ({ text, ...p }) => progress(text, p) });
      setupAbort = null;
      if (bail()) return;
    }
    // Every start, not only after an install: what a locked file kept from
    // being removed last time (Windows) goes now. Never fails startup.
    // The graphics card's runtime can be half installed: see src/gpusetup.js.
    // Not while something still has to be installed, which can use what is there.
    if (!behindWindow) {
      const installing = gpuSetupMod.keptDownload({
        installing: readSettings().gpuDownload,
        active: flavor,
        detected: cardFlavor(),
      });
      const leftover = runtime.gc({ installing: installing ? path.basename(gpuRuntime(paths, uv, installing).venvDir) : null });
      if (leftover.length) console.log(`[kotoba] couldn't remove from the runtime dir yet: ${leftover.join(", ")}`);
      // A ROCm runtime installed before it was shrunk to this computer's GPU
      // (src/rocmprune.js): shrink it now, once (~7 GB).
      const freed = runtime.shrink();
      if (freed) console.log(`[kotoba] removed ${(freed / 1e9).toFixed(1)} GB of GPU code for other GPUs from the runtime`);
    }

    // Where the api and the engine listen (src/endpoint.js): their unix
    // sockets, or on Windows loopback ports. Port 0 there means "bind a free
    // one yourself and report it": procs fills these objects in from what
    // each process prints, so everything holding them (the scheme handler,
    // the phone service, engines.js) sees the real port (ADR 0037). Only
    // dev mode's uvicorn --reload needs a fixed api port up front.
    /** @type {string | { host: string, port: number }} */
    let apiEp = paths.apiSock;
    /** @type {string | { host: string, port: number }} */
    let engineEp = WIN ? null : paths.engineSocks.kokoro[0];
    if (WIN) {
      apiEp = { host: endpointMod.LOOPBACK, port: DEV_SERVER ? await endpointMod.freePort() : 0 };
      engineEp = { host: endpointMod.LOOPBACK, port: 0 };
      if (bail()) return;
    }

    // Voice models this runtime can run (no VoxCPM2 without a GPU; none on
    // Windows yet) and their sockets.
    const offered = offeredModels();
    const modelSocks = Object.fromEntries(offered.map((id) => [id, paths.engineSocks[id][0]]));
    // On a CPU they need more than the base runtime has: installed when the
    // first one is turned on (ADR 43).
    const modelPackages =
      flavor === "cpu" && offered.length
        ? runtimeMod.createModelPackages({ baseDir: paths.runtimeDir, lockDir: paths.lockDir, uv, run: runMod.run, python: runtime.python })
        : null;
    const early = await earlyApiMod.connect(earlyApi);
    earlyApi = null;
    const p = procsMod.createProcs({
      specs: procsMod.processSpecs({
        modelSocks,
        python: apiRuntime.python,
        cardLater: plan.cardLater,
        later: behindWindow ? { sitePackages: reader ? runtime.sitePackages : null } : null,
        apiSock: apiEp,
        engineSock: engineEp,
        pythonPath: paths.pythonPath,
        flavor,
        dataDir: paths.dataDir,
        modelsDir: paths.modelsDir,
        staticDir: paths.staticDir,
        logDir: paths.logDir,
        appVersion: app.getVersion(),
        homeDir: os.homedir(),
        token: TOKEN,
        baseEnv: { ...childBaseEnv(), ...startFailMod.forcedDowngradeEnv(readSettings()) },
        reload: DEV_SERVER
          ? { apiDirs: [path.join(REPO_DIR, "apps", "api", "app"), path.join(REPO_DIR, "packages", "textpipe", "textpipe")] }
          : null,
      }),
      apiSock: apiEp,
      engineSock: engineEp,
      engineSocks: WIN ? [engineEp] : Object.values(paths.engineSocks).flat(),
      // Any of them: a start that was killed can have had its api in the one
      // for reading and its engine in another.
      venvDir: path.join(paths.runtimeDir, "venv-"),
      logDir: paths.logDir,
      pidFile: paths.pidFile,
      spawn: earlyApiMod.spawnWith(early, { spawn, isAlive: procsMod.defaultIsAlive }),
      onCrash: (name, code) => handleCrash(p, name, code),
      // Windows has no SIGTERM: ask the api to exit cleanly before the
      // taskkill. Not under uvicorn --reload, whose supervisor would stay.
      requestApiShutdown:
        WIN && !DEV_SERVER
          ? () => schemeMod.requestOverSocket(apiEp, { method: "POST", path: "/api/shutdown", token: TOKEN, timeoutMs: 3000 })
          : null,
    });
    const engineEnv = { python: runtime.python, pythonPath: paths.pythonPath, flavor, dataDir: paths.dataDir, modelsDir: paths.modelsDir, homeDir: os.homedir(), token: TOKEN, baseEnv: childBaseEnv(), modelPackages: modelPackages?.dir };
    engines = enginesMod.createEngines({
      procs: p,
      specFor: (engineId, name, sock) => procsMod.engineSpec({ ...engineEnv, engineId, name, sock }),
      // Windows: only Kokoro, one of it, on the port it reported.
      socketFor: (engineId, k) => (WIN ? engineEp : paths.engineSocks[engineId][k - 1]),
      apiRequest: (opts) => schemeMod.requestOverSocket(apiEp, { ...opts, token: TOKEN }),
      offered,
      launched: WIN ? ["kokoro"] : [], // by p.up(), below
      // Several processes of one engine only help on a graphics card.
      pools: !WIN && gpuMod.GPU_FLAVORS.includes(flavor),
      packages: modelPackages,
      freemem: os.freemem,
      log: (m) => console.log(`[kotoba] ${m}`),
    });

    progress("Checking for leftover processes…", { fraction: setupMode ? 1 : null });
    if (await p.killStale()) console.log("[kotoba] stopped processes left over from a previous run");

    if (bail()) return;
    progress("Starting Kotoba…", { fraction: setupMode ? 1 : null });
    procs = p;
    schemeCtx = {
      socketPath: apiEp,
      distDir: paths.staticDir,
      coverCache,
      apiReady: answering,
    };
    // Windows: resolves once the engine has reported its port and the api
    // has been started with it (Linux: at once).
    const up = p.up();
    // After setup the window is there already, and after Retry it comes once
    // the api answers: until then the splash says how it goes.
    const opened = setupMode || splashWin ? null : openAppWindow();
    opened?.catch(() => {}); // it is awaited below, maybe after another failure
    startPhone();
    if (agentAccess) {
      agentAccess
        .start({ base: path.dirname(paths.dataDir), sourceDir: paths.agentDir, python: apiRuntime.python, socket: paths.agentSock })
        .catch((err) => console.error("[kotoba] the kotoba command isn't available:", err.message));
    }
    await up;
    if (bail()) return;

    progress("Waiting for Kotoba to answer…", { fraction: setupMode ? 1 : null });
    if (!(await p.waitHealthy(120_000))) {
      if (bail()) return;
      const logs = p.logs();
      const known = startFailMod.explainStartFailure(logs);
      return known
        ? fail(known.title, "", { advice: known.advice, details: logs })
        : fail("Kotoba didn't start", logs);
    }
    if (bail()) return;
    apiAnswered = true;
    letRequestsThrough();
    clearForcedDowngrade();
    if (!WIN && !reader) earlyApiMod.remember(paths.runtimeDir, runtime.python);

    // Everything but reading.
    const startVoice = () => {
      engines.start();
      // An update's setup can come in the middle of it. One that the card needs
      // help with says so, unless the CPU was picked meanwhile.
      const wanted = gpuMod.choiceFromSettings(readSettings()) !== "cpu";
      if (plan.cardLater && wanted && cardHelp(gpuInfo.flavor)) void gpuSetup?.start();
      else gpuSetup?.resume();
    };
    const checkPrograms = async () => {
      const missing = await findMissingPrograms();
      if (!bail() && p === procs) noticeMissingPrograms(missing);
    };
    if (behindWindow) {
      const win = appWin;
      if (!win || win.isDestroyed()) return;
      setupMode = false;
      if (splashWin && !splashWin.isDestroyed()) splashWin.destroy();
      openFiles.ready();
      updateChecker().start();
      const say = (status) => sendSetup({ ...status, stage: "voice" });
      say({ phase: "progress", text: "Getting ready to download…", fraction: 0, detail: "" });
      laterSetup = laterSetupMod.createLaterSetup({
        install: installRest,
        explain: (err) => setupFailMod.setupFailScreen(err, setupWhere),
        done: async () => {
          const r = await schemeMod.requestOverSocket(apiEp, { method: "PUT", path: "/api/setup", token: TOKEN });
          if (r.status !== 204) throw new Error(`PUT /api/setup -> ${r.status}`);
          if (bail()) return;
          earlyApiMod.remember(paths.runtimeDir, runtime.python);
          console.log("[kotoba] the voice is installed");
          startVoice();
        },
        onStatus: say,
        log: (m) => console.log(`[kotoba] ${m}`),
      });
      void laterSetup.start();
      void checkPrograms();
      console.log("[kotoba] ready to read; downloading the voice");
      if (fallbackFrom) warnCpuFallback(win, fallbackFrom);
      return;
    }

    if (setupMode && appWin && !appWin.isDestroyed()) {
      // Setup is done and the api answers: reload the page under the popup,
      // since everything it fetched so far got a 503 (and an EventSource
      // that got one never retries).
      sendStatus({ phase: "ready", text: "Kotoba is ready", fraction: 1 });
      setupMode = false;
      setupStatus = { phase: "ready" };
      await new Promise((r) => setTimeout(r, 400));
      if (bail() || !appWin || appWin.isDestroyed()) return;
      // After the reload, or the page that is going away could take the news.
      appWin.webContents.once("did-finish-load", () => openFiles.ready());
      appWin.webContents.reloadIgnoringCache();
      startVoice();
      updateChecker().start();
      console.log("[kotoba] ready (after first-run setup)");
      if (fallbackFrom) warnCpuFallback(appWin, fallbackFrom);
      return;
    }

    // Files to open needn't wait for the page: it asks for them when it's there.
    openFiles.ready();
    const win = await (opened || openAppWindow());
    if (!win || bail()) return;
    win.show();
    if (splashWin && !splashWin.isDestroyed()) splashWin.destroy();
    startVoice();
    updateChecker().start();
    if (!WIN) void checkPrograms();
    console.log("[kotoba] ready");
    if (fallbackFrom) warnCpuFallback(win, fallbackFrom);
  } catch (err) {
    if (bail()) return; // errors from a killed child / closed window on the way out
    // runtime.js and prefetch() throw with the command's own tail output
    // in the message already, which is exactly what "Show details" wants.
    // A window created but never shown would keep the app alive invisibly.
    if (appWin && !appWin.isDestroyed() && !appWin.isVisible()) appWin.destroy();
    const message = err && err.message ? err.message : String(err);
    if (setupMode) {
      // Named by its cause when it's recognizable (no internet, a full disk,
      // ...), with what to do; uv's output folded under "Show details" (#253).
      // Downloads are kept: Retry (or the next launch) continues from here.
      const screen = setupFailMod.setupFailScreen(err, setupWhere);
      fail(screen.text, screen.detail, { advice: screen.advice, details: screen.details });
    } else {
      fail("Something went wrong", message);
    }
  } finally {
    setupAbort = null;
    starting = false;
  }
}

// A GPU was picked in Settings but isn't there, so this launch runs on the
// CPU. Says so on every launch until the user ticks "Don't show this
// again" (stored as hideCpuFallbackWarning in settings.json). Not awaited:
// the app is already usable behind it.
function warnCpuFallback(win, from) {
  if (readSettings().hideCpuFallbackWarning === true) return;
  const { message, detail } = gpuMod.fallbackWarning(from);
  dialog
    .showMessageBox(win, { type: "warning", title: "Kotoba", message, detail, buttons: ["OK"], checkboxLabel: "Don't show this again" })
    .then(({ checkboxChecked }) => {
      if (checkboxChecked) writeSettings({ hideCpuFallbackWarning: true });
    })
    .catch(() => {});
}

// A process died on its own. Before the app window is up, start() is
// already about to report it (waitHealthy returns false). Once it's up,
// swap the app window for the splash with the error and a Retry, since
// the web app would otherwise just stop working without saying why.
function handleCrash(p, name, code) {
  if (quitting || p !== procs) return;
  console.error(`[kotoba] ${name} exited unexpectedly (${code})`);
  openFiles.notReady();
  // start() is still waiting for the api and reports it there.
  if (!apiAnswered || setupMode || !appWin || appWin.isDestroyed()) return;
  // One that was started early (src/earlyapi.js) can't say how it ended.
  const detail = `The ${name === "api" ? "Kotoba server" : "speech engine"} stopped${code === null ? "" : ` (exit ${code})`}.\n\n${p.logs()}`;
  // Splash first, so closing the app window never leaves zero windows
  // (which would quit the app).
  createSplashWindow({
    onLoad: () => fail("Kotoba stopped unexpectedly", detail),
    bounds: appWin.getBounds(),
  });
  appWin.destroy();
  overlay?.hide();
}

// Injects a full-page "Stopping…" overlay with executeJavaScript, which
// works whether the current page is splash.html or the loaded Kotoba app.
// Only visible for Quit/Ctrl-Q/signals: closing the window removes the
// window first, so there's nothing left to draw on.
//
// The page also saves the place and the listening time now, as it does when
// its window closes: that comes after the api is gone. Resolves when it had
// a moment for that.
async function showStoppingOverlay() {
  const win = currentWindow();
  if (!win) return;
  const fg = nativeTheme.shouldUseDarkColors ? "#f5f5f7" : "#1d1d1f";
  const js = `
    (() => {
      const o = document.createElement("div");
      o.id = "kotoba-stopping-overlay";
      o.style.cssText = "position:fixed;inset:0;z-index:2147483647;display:flex;align-items:center;justify-content:center;background:${theme.background("app")};color:${fg};font:14px system-ui,-apple-system,sans-serif;";
      o.textContent = "Stopping Kotoba…";
      document.body.appendChild(o);
      window.dispatchEvent(new Event("beforeunload"));
      return new Promise((done) => setTimeout(done, 200));
    })();
  `;
  await Promise.race([win.webContents.executeJavaScript(js).catch(() => {}), new Promise((r) => setTimeout(r, 1000))]);
}

// Kotoba again once this one has stopped (shutdown's last step), if that was
// asked for: by a Restart button, or by opening it while it was stopping.
const reopen = relaunchMod.createReopen((files) => {
  const args = [...process.argv.slice(1, process.argv.length - OWN_ARGS.length), ...openFilesMod.argsWithoutFiles(OWN_ARGS, process.cwd())];
  relaunchMod.relaunch({ app, args: [...args, ...files] });
});

// Stop the processes, then really quit. Runs once, however we got here
// (window close, Ctrl-Q, a signal, or the splash "Quit" button). The final
// step is app.quit(), not app.exit(): a normal quit goes through
// `will-quit`, which electronmon's hook (dev mode) uses to exit with the
// code that makes it restart the app; app.exit() would skip that.
async function shutdown() {
  if (quitting) return;
  quitting = true;
  console.log("[kotoba] shutting down…");
  if (overlay) overlay.stop();
  if (updates) updates.stop();
  if (phone) await phone.stop().catch(() => {});
  if (agentAccess) await agentAccess.stop().catch(() => {});
  // Kill in-flight runtime installs / model downloads (src/run.js) so a
  // quit during first-run setup doesn't orphan uv/python, and stop the big
  // wheel downloads (their .part files stay, for the next launch to resume).
  if (setupAbort) setupAbort.abort();
  if (laterSetup) void laterSetup.stop();
  if (gpuSetup) gpuSetup.stop();
  if (engines) engines.stop(); // also stops installing the voice models' packages
  await runMod.killAll();
  if (procs) {
    console.log("[kotoba] stopping processes…");
    await showStoppingOverlay();
    try {
      await procs.down();
      console.log("[kotoba] processes stopped");
    } catch (err) {
      console.error("[kotoba] procs.down() failed:", err);
    }
  }
  // Windows: a checked installer that waits runs now that nothing of
  // Kotoba's is running: started by "Restart to update", or by quitting
  // after "Later" (src/updateinstall.js). It opens the new version itself;
  // a Kotoba started next to it would be in its way.
  let installing = false;
  if (updateInstaller) {
    try {
      installing = updateInstaller.runInstaller({ restart: restartIntoInstaller || reopen.asked() });
    } catch (err) {
      console.error("[kotoba] running the update installer failed:", err);
    }
  }
  // A macrotask first: when nothing needed stopping (quit during setup's
  // downloads, or from an error screen) we get here within the same turn as
  // the before-quit we cancelled, and Electron then closes the windows but
  // drops this quit -- the process stayed alive with no window.
  await new Promise((r) => setTimeout(r, 0));
  if (!installing) reopen.run();
  app.quit();
}

// Splash-only actions (preload.js). Only the splash window's own main
// frame may send them, the same kind of sender check as the app window's
// handlers below.
function fromSplashWindow(event) {
  return !!splashWin && !splashWin.isDestroyed() && event.sender === splashWin.webContents && !!event.senderFrame && event.senderFrame === event.sender.mainFrame;
}

ipcMain.on("kotoba:action", (event, id, payload) => {
  if (!fromSplashWindow(event)) return;
  runAction(id, payload);
});

// The same actions from the app window during setup; once books can be opened
// only "try the download again" and "copy" (app-preload.js's kotobaDesktop.setup).
ipcMain.on("kotoba:setup:action", (event, id, payload) => {
  if (!fromAppWindow(event)) return;
  if (setupMode || id === "copy") runAction(id, payload);
  else if (id === "retry") void laterSetup?.start();
});
ipcMain.handle("kotoba:setup:get", (event) => {
  if (!fromAppWindow(event)) throw new Error("not allowed");
  return setupStatus;
});

function runAction(id, payload) {
  switch (id) {
    case "retry":
      start();
      break;
    case "use-cpu":
      writeSettings({ computeDevice: "cpu", preferCpu: undefined });
      start();
      break;
    case "quit":
      shutdown();
      break;
    case "copy":
      if (typeof payload === "string") clipboard.writeText(payload);
      break;
  }
}

// Screen overlay (opt-in setting): the web app reports the sentence being
// read; src/overlay.js publishes it for the Omarchy shell plugin. Fire and
// forget, and only from the loaded Kotoba app (same origin check as the
// folder picker); the payload is validated/capped in src/overlay.js.
ipcMain.on("kotoba:overlay", (event, state) => {
  if (!overlay || !securityMod.isAppUrl(event.sender.getURL(), APP_URL)) return;
  overlay.set(state);
});

// First start: a folder for the books of someone who has none.
ipcMain.handle("kotoba:make-books-folder", async (event) => {
  if (!securityMod.isAppUrl(event.sender.getURL(), APP_URL)) return null;
  return booksFolderMod.makeBooksFolder(os.homedir());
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
      title: "Kotoba", // Windows shows the package name otherwise
      message: "That folder is outside your home folder",
      detail: `Kotoba can only use folders inside ${home}, since that's where it looks for your library.`,
    });
    return null;
  }
  return chosen;
});

// A place to keep audio, which is often another drive: anywhere the user picks.
// The api checks that it can be used (apps/api/app/services/audio_locations.py).
ipcMain.handle("kotoba:pick-storage-folder", async (event) => {
  if (!securityMod.isAppUrl(event.sender.getURL(), APP_URL)) return null;
  const win = BrowserWindow.fromWebContents(event.sender) || undefined;
  const result = await dialog.showOpenDialog(win, {
    title: "Choose a drive or folder for your audio",
    properties: ["openDirectory", "createDirectory"],
  });
  return result.canceled ? null : result.filePaths[0] || null;
});

// "Open with > Kotoba": imports through the api like an upload, then the web
// app (window.kotobaDesktop.openedFiles) refreshes its library and shows
// the book.
function tellOpenedFiles(patch) {
  openedFiles = { ...openedFiles, ...patch };
  if (appWin && !appWin.isDestroyed()) appWin.webContents.send("kotoba:opened-files:changed");
}
const openFiles = openFilesMod.createOpenFiles({
  upload: (file, single) => openFilesMod.uploadFile({ endpoint: schemeCtx.socketPath, token: TOKEN, file, single }),
  changed: () => tellOpenedFiles({ changed: true }),
  openDoc: (docId) => tellOpenedFiles({ docId }),
  report: (problems) => {
    const win = currentWindow();
    if (quitting || !win) return;
    dialog.showMessageBox(win, { type: "warning", title: "Kotoba", buttons: ["OK"], ...openFilesMod.problemMessage(problems) }).catch(() => {});
  },
});
ipcMain.handle("kotoba:opened-files:take", (event) => {
  if (!fromAppWindow(event)) throw new Error("not allowed");
  const news = openedFiles;
  openedFiles = { docId: null, changed: false };
  return news;
});

// Queue -> "Couldn't finish" details -> "Open log folder": always the fixed
// log directory, never a renderer-supplied path (src/openlogs.js).
ipcMain.handle("kotoba:open-logs", (event) =>
  require("./src/openlogs").openLogFolder({
    senderUrl: event.sender.getURL(),
    appUrl: APP_URL,
    logDir: pathsMod.logDir({ env: process.env, homeDir: os.homedir() }),
    isAppUrl: securityMod.isAppUrl,
    openPath: (p) => shell.openPath(p),
    mkdir: (p) => fs.mkdirSync(p, { recursive: true }),
  }),
);

// Settings -> "Open folder": the saved library folder (src/openlibrary.js).
ipcMain.handle("kotoba:open-library", (event) =>
  require("./src/openlibrary").openLibraryFolder({
    senderUrl: event.sender.getURL(),
    appUrl: APP_URL,
    isAppUrl: securityMod.isAppUrl,
    getSettings: () => apiGet("/api/settings"),
    isDirectory: (p) => fs.promises.stat(p).then((s) => s.isDirectory(), () => false),
    openPath: (p) => shell.openPath(p),
    homeDir: os.homedir(),
  }),
);

// Phone companion (ADR 0032): window.kotobaDesktop.phone in app-preload.js.
// The service runs for the app's lifetime from the moment the api socket is
// known (it dials out; no panel needed). Starting it is best-effort: a
// failure is logged and the IPC methods then report it.
function startPhone() {
  if (phone) return;
  // Dev-only hooks (never in a packaged app): KOTOBA_PHONE_EXTRA_HOSTS adds
  // sweep targets (e.g. 127.0.0.1 for an adb-forwarded emulator), and SIGUSR2
  // logs a fresh pairing uri (no camera needed).
  const extraHosts = DEV ? parseExtraHosts(process.env.KOTOBA_PHONE_EXTRA_HOSTS) : [];
  // apiSocket is a getter: on Windows each start (Retry) picks a new api port.
  const phoneParent = pathsMod.phoneParentDir({ userDataDir: app.getPath("userData"), env: process.env, homeDir: os.homedir() });
  // The shipped voice samples, for the phone's Prepare sheet: in the web
  // build, and (dev, before a build) the web app's public folder.
  const staticDir = schemeCtx.distDir;
  const samplesDirs = [path.join(staticDir, "voice-samples")];
  if (DEV) samplesDirs.push(path.join(path.dirname(staticDir), "public", "voice-samples"));
  phone = new PhoneService({ userDataDir: phoneParent, apiSocket: () => schemeCtx.socketPath, apiToken: TOKEN, appVersion: app.getVersion(), extraHosts, samplesDirs });
  if (DEV && !WIN) {
    process.on("SIGUSR2", () => {
      phone
        .createPairing()
        .then((p) => console.log(`[phone] dev pairing uri: ${p.uri}`))
        .catch((err) => console.error("[phone] dev pairing failed:", err.message));
    });
  }
  phone.on("status", (evt) => {
    if (appWin && !appWin.isDestroyed()) appWin.webContents.send("kotoba:phone:status", evt);
  });
  phone.start().catch((err) => console.error("[kotoba] phone companion failed to start:", err.message));
}

function phoneService() {
  if (!phone) throw new Error("Kotoba is still starting");
  return phone;
}

// Same guard as the folder picker: the sender must be the app window itself
// (its main frame, on kotoba://app).
function fromAppWindow(event) {
  return (
    !!appWin &&
    !appWin.isDestroyed() &&
    event.sender === appWin.webContents &&
    !!event.senderFrame &&
    event.senderFrame === event.sender.mainFrame &&
    securityMod.isAppUrl(event.sender.getURL(), APP_URL)
  );
}

const PHONE_HANDLERS = {
  createPairing: () => phoneService().createPairing(),
  cancelPairing: () => phoneService().cancelPairing(),
  listDevices: () => phoneService().listDevices(),
  status: () => phoneService().status(),
  sendToPhone: (arg) => {
    const { deviceId, exportId } = arg && typeof arg === "object" ? arg : {};
    if (typeof deviceId !== "string" || typeof exportId !== "string") throw new Error("bad arguments");
    return phoneService().sendToPhone(deviceId, exportId);
  },
  revokeDevice: (id) => (typeof id === "string" ? phoneService().revokeDevice(id) : false),
};
for (const [name, fn] of Object.entries(PHONE_HANDLERS)) {
  ipcMain.handle(`kotoba:phone:${name}`, async (event, arg) => {
    if (!fromAppWindow(event)) throw new Error("not allowed");
    return fn(arg);
  });
}

// Settings -> "Updates" (window.kotobaDesktop.updates in app-preload.js).
// The window can't reach the network (ADR 0030), so the request is made
// here; src/updates.js says when and what. Electron's fetch, unlike Node's,
// uses the system's proxy settings.
function updateChecker() {
  if (!updates) {
    updates = updatesMod.createUpdates({
      fetch: (url, opts) => net.fetch(url, opts),
      readSettings,
      writeSettings,
      currentVersion: app.getVersion(),
      packageManager: updatesMod.installedBy(process.resourcesPath),
      installer: installer(),
      onFound: (release) => {
        if (appWin && !appWin.isDestroyed()) appWin.webContents.send("kotoba:updates:found", release);
      },
      log: (m) => console.log(`[kotoba] ${m}`),
    });
  }
  return updates;
}

function installer() {
  if (!updateInstaller) {
    updateInstaller = updateInstallMod.createInstaller({
      fetch: (url, opts) => net.fetch(url, opts),
      kind: updateInstallMod.installKind({ isPackaged: app.isPackaged, resourcesPath: process.resourcesPath }),
      appImagePath: process.env.APPIMAGE || "",
      tempDir: app.getPath("temp"),
      onChange: (state) => {
        if (appWin && !appWin.isDestroyed()) appWin.webContents.send("kotoba:updates:install", state);
      },
      log: (m) => console.log(`[kotoba] ${m}`),
    });
    updateInstaller.cleanup();
  }
  return updateInstaller;
}

// The api, from the main process (the backup before an install, the
// library's format).
const apiPost = (urlPath, json) =>
  schemeMod.requestOverSocket(schemeCtx.socketPath, { method: "POST", path: urlPath, token: TOKEN, json, timeoutMs: 120000 });
const apiGet = (urlPath) => schemeMod.requestOverSocket(schemeCtx.socketPath, { path: urlPath, token: TOKEN });

// A forced downgrade (#320) lets an older Kotoba open a newer library
// (#317). Once a version that knows the library's format runs again, the
// flag goes. Answers aside, nothing here may stop the start.
function clearForcedDowngrade() {
  const settings = readSettings();
  if (settings.allowNewerLibrary !== true) return;
  apiGet("/api/health")
    .then(({ body }) => {
      if (versionsMod.shouldClearForced(readSettings(), body)) {
        writeSettings({ allowNewerLibrary: undefined, forcedDowngrade: undefined });
        console.log("[kotoba] this version knows the library's format: forced downgrade cleared");
      }
    })
    .catch(() => {});
}

let versionList = null; // src/versions.js: "All versions", only on a click (#320)
function versions() {
  if (!versionList) {
    const backupMod = require("./src/backup");
    const backupDir = () => path.join(app.getPath("documents"), "Kotoba backups");
    versionList = versionsMod.createVersions({
      fetch: (url, opts) => net.fetch(url, opts),
      currentVersion: app.getVersion(),
      librarySchema: async () => {
        const { body } = await apiGet("/api/health");
        return body && body.library && Number.isSafeInteger(body.library.schema) ? body.library.schema : null;
      },
      installer: installer(),
      backup: (version, { forced }) =>
        backupMod.autoBackup({
          request: apiPost,
          get: apiGet,
          dir: backupDir(),
          name: backupMod.autoBackupName({ version, current: app.getVersion(), forced }),
        }),
      discardBackup: (file) => fs.promises.rm(file, { force: true }),
      pruneBackups: () => {
        // A forced downgrade's backup made by 1.0.0, which didn't name it so.
        const { forcedDowngrade } = readSettings();
        return backupMod.pruneAutoBackups({
          dir: backupDir(),
          keep: forcedDowngrade && forcedDowngrade.backup ? [forcedDowngrade.backup] : [],
          log: (m) => console.log(`[kotoba] ${m}`),
        });
      },
      writeSettings,
      testBuilds: () => updateChecker().state().testBuilds,
      log: (m) => console.log(`[kotoba] ${m}`),
    });
  }
  return versionList;
}

// check() answers { error } instead of throwing: Electron puts "Error
// invoking remote method" in front of a thrown message. install() answers
// the installer's state, with any failure in it.
const UPDATE_HANDLERS = {
  get: () => updateChecker().state(),
  check: () => updateChecker().check().catch((err) => ({ error: err.message })),
  setWeekly: (on) => updateChecker().setWeekly(on === true),
  skip: (version) => updateChecker().skip(version),
  setTestBuilds: (on) => updateChecker().setTestBuilds(on === true),
  // Every version the user can pick (#320).
  versions: () => versions().list().catch((err) => ({ error: err.message })),
  // { version, confirm }: a backup first, then download and check. An older
  // library format needs `confirm` (the version, typed by the user). A test
  // build only while "Show test builds" is on (#321).
  install: (arg) => {
    const { version, confirm } = typeof arg === "string" ? { version: arg, confirm: null } : arg || {};
    if (updatesMod.isTestVersion(version) && !updateChecker().state().testBuilds)
      return { error: "Turn on Show test builds to install a test build." };
    return versions()
      .install(version, { confirm: typeof confirm === "string" ? confirm : null })
      .catch((err) => ({ error: err.message }));
  },
  cancelInstall: () => installer().cancel(),
  // AppImage: the new file is already in place, so start it. Windows: run
  // the installer once Kotoba has stopped; it starts the new version.
  restart: () => {
    const inst = installer();
    if (!inst.pending()) return false;
    if (inst.state().kind === "appimage") reopen.ask();
    else restartIntoInstaller = true;
    shutdown();
    return true;
  },
};
for (const [name, fn] of Object.entries(UPDATE_HANDLERS)) {
  ipcMain.handle(`kotoba:updates:${name}`, async (event, arg) => {
    if (!fromAppWindow(event)) throw new Error("not allowed");
    return fn(arg);
  });
}

// Settings -> "Appearance" (window.kotobaDesktop.theme in app-preload.js).
for (const [name, fn] of Object.entries({ get: theme.get, set: theme.set })) {
  ipcMain.handle(`kotoba:theme:${name}`, async (event, arg) => {
    if (!fromAppWindow(event)) throw new Error("not allowed");
    return fn(arg);
  });
}
// The `kotoba` command for coding agents and scripts (src/agent, ADR 55).
const agentAccess = WIN
  ? null
  : require("./src/agent").createAgentAccess({
      readSettings,
      writeSettings,
      writeFile: path.join(path.dirname(settingsFile()), "agent.json"),
      apiSocket: () => schemeCtx && schemeCtx.socketPath,
      token: TOKEN,
      homeDir: os.homedir(),
      log: (m) => console.log(`[kotoba] ${m}`),
    });
// Also when the system switches: what shows behind the page while resizing.
nativeTheme.on("updated", () => {
  if (splashWin && !splashWin.isDestroyed()) splashWin.setBackgroundColor(theme.background("splash"));
  if (appWin && !appWin.isDestroyed()) appWin.setBackgroundColor(theme.background("app"));
});

// Settings -> "Speech engine runs on" (window.kotobaDesktop.compute in
// app-preload.js). A new choice takes effect on the next start, so set()
// only saves it; restart() relaunches the app.
function gpuState() {
  const state = gpuSetup?.state() ?? null;
  return state && { ...state, offer: state.offer && offerGpu };
}
const COMPUTE_HANDLERS = {
  get: () => ({
    choice: gpuMod.choiceFromSettings(readSettings()),
    active: activeFlavor,
    fallbackFrom,
    // KOTOBA_FLAVOR beats the saved choice (src/gpu.js); the UI says so.
    overridden: ["cpu", "rocm", "cuda"].includes(process.env.KOTOBA_FLAVOR),
    ...gpuMod.hostOptions(),
    gpu: gpuState(),
  }),
  // The graphics card (src/gpusetup.js): these answer with nothing, what
  // happens comes as "kotoba:compute:gpu".
  startGpu: () => void gpuSetup?.start(),
  laterGpu: () => void gpuSetup?.later(),
  cancelGpu: () => void gpuSetup?.cancel(),
  set: (choice) => {
    if (!gpuMod.hostOptions().choices.includes(choice)) throw new Error("bad choice");
    gpuSetup?.cancel();
    writeSettings({ computeDevice: choice, preferCpu: undefined });
    return true;
  },
  restart: () => {
    reopen.ask();
    shutdown();
    return true;
  },
};
for (const [name, fn] of Object.entries(COMPUTE_HANDLERS)) {
  ipcMain.handle(`kotoba:compute:${name}`, async (event, arg) => {
    if (!fromAppWindow(event)) throw new Error("not allowed");
    return fn(arg);
  });
}

// Settings -> "Backup" (window.kotobaDesktop.backup in app-preload.js).
// Answers { error } instead of throwing, like the update check.
const backups = require("./src/backup").createBackup({
  dialog,
  documentsDir: () => app.getPath("documents"),
  request: (urlPath, json, timeoutMs) =>
    schemeMod.requestOverSocket(schemeCtx.socketPath, { method: "POST", path: urlPath, token: TOKEN, json, timeoutMs }),
});
const BACKUP_HANDLERS = {
  create: (win, options) => backups.create(win, options),
  choose: (win) => backups.choose(win),
  restore: (_win, libraryFolder) => backups.restore(libraryFolder),
  restart: () => COMPUTE_HANDLERS.restart(),
};
for (const [name, fn] of Object.entries(BACKUP_HANDLERS)) {
  ipcMain.handle(`kotoba:backup:${name}`, async (event, arg) => {
    if (!fromAppWindow(event)) throw new Error("not allowed");
    try {
      return { value: await fn(appWin, arg) };
    } catch (err) {
      return { error: err.message };
    }
  });
}

// A second start hands its files over as `additionalData`: resolved against
// its own working directory, and without the switches Chromium mixes into
// the argv that `second-instance` gets.
const launchFiles = openFilesMod.filesFromArgs(OWN_ARGS, process.cwd());
if (!app.requestSingleInstanceLock({ files: launchFiles })) {
  // Either Kotoba is open already (it takes over), or the lock couldn't be
  // made: then quitting without a word looks like nothing happened.
  const found = pathsMod.firstNotWritable([app.getPath("userData")]);
  if (found) {
    const text = `${found.path} can't be written to (${found.code}). Check the folder's owner and permissions, then open Kotoba again.`;
    console.error(`[kotoba] error: ${text}`);
    app.whenReady().then(() => {
      dialog.showErrorBox("Kotoba can't write to its settings folder", text);
      app.quit();
    });
  } else app.quit();
} else {
  openFiles.add(launchFiles);
  app.on("second-instance", (_event, _argv, _cwd, /** @type {any} */ data) => {
    const files = data && Array.isArray(data.files) ? data.files.filter((f) => typeof f === "string") : [];
    // Still stopping: this Kotoba can't open anything any more.
    if (quitting) return reopen.ask(files);
    openFiles.add(files);
    const win = currentWindow();
    if (win) {
      if (win.isMinimized()) win.restore();
      win.focus();
    }
  });

  electronReady = app.whenReady().then(() => {
    theme.apply();
    setupAppSession();
  });
  // Not waiting for that: the api starts while Electron still does.
  start();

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
