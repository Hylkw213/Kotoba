// Kotoba desktop launcher.
//
// Opening the app starts the Docker stack and shows Kotoba in a window;
// closing the window stops the stack again, so nothing keeps running in
// the background. The UI for the app itself is the normal web app served
// by the api container -- this file only manages the containers, a splash
// screen that reports progress/errors, and window lifecycle.
//
// Evolved from the apps/desktop proof of concept (single window, docker
// checked with a plain `docker info`). Two changes of substance since:
//  - The lifecycle now runs through src/{docker,gpu,paths,stack}.js
//    (owned by a parallel workstream) instead of shelling out inline, so
//    it also handles GHCR images, GPU flavor and a real data dir.
//  - The app page is a *second* BrowserWindow with its own, separate
//    preload (app-preload.js, not splash's preload.js), so the
//    contextBridge API splash.html gets (retry/quit/status) can never
//    reach the loaded Kotoba app, and vice versa (see createAppWindow).
const { app, BrowserWindow, ipcMain, dialog, shell, clipboard } = require("electron");
const path = require("node:path");
const fs = require("node:fs");
const os = require("node:os");

const dockerMod = require("./src/docker");
const gpuMod = require("./src/gpu");
const pathsMod = require("./src/paths");
const stackMod = require("./src/stack");

// Lets users skip `--ozone-platform-hint=auto` on the command line; Electron
// on Wayland otherwise falls back to XWayland with blurry scaling.
app.commandLine.appendSwitch("ozone-platform-hint", "auto");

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
const APP_URL = "http://127.0.0.1:8000";
// Unpackaged (npm start from the checkout) or KOTOBA_DEV=1 means "run
// against this repo's own docker-compose.yml and locally built images",
// exactly like the POC -- packaged builds always use GHCR images.
const DEV = !app.isPackaged || process.env.KOTOBA_DEV === "1";

let splashWin = null; // shows progress/errors; gets the preload bridge
let appWin = null; // shows the loaded Kotoba app; gets app-preload.js only
let stack = null; // the object src/stack.js's createStack() returns
let stackAttempted = false; // true once we've called pull/up -- controls whether shutdown runs `down`
let quitting = false;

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
  sendStatus({ phase: "error", text, detail: detail || "", command: opts.command, buttons });
}

// Best-effort distro detection for the "Docker isn't installed" screen --
// wrong or unknown distro just falls back to a docs link, never a dead end.
function readOsRelease() {
  try {
    const text = fs.readFileSync("/etc/os-release", "utf8");
    const fields = {};
    for (const line of text.split("\n")) {
      const m = line.match(/^([A-Z_]+)=(.*)$/);
      if (m) fields[m[1]] = m[2].replace(/^"|"$/g, "");
    }
    return fields;
  } catch {
    return {};
  }
}
function installInstructions() {
  const { ID = "", ID_LIKE = "" } = readOsRelease();
  const id = `${ID} ${ID_LIKE}`.toLowerCase();
  if (id.includes("arch")) {
    return "sudo pacman -S --needed docker docker-compose && sudo systemctl enable --now docker";
  }
  if (id.includes("fedora") || id.includes("rhel")) {
    return "sudo dnf install -y moby-engine docker-compose-plugin && sudo systemctl enable --now docker";
  }
  if (id.includes("debian") || id.includes("ubuntu")) {
    return "sudo apt install -y docker.io docker-compose-v2 && sudo systemctl enable --now docker";
  }
  return "See https://docs.docker.com/engine/install/ for your distribution, then enable and start the docker service.";
}

function attachExternalLinkHandling(win) {
  // Anything that would open a new window (target=_blank, window.open)
  // goes to the system browser instead of a second Electron window.
  win.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url);
    return { action: "deny" };
  });
  // Same for same-tab navigation away from our own pages (splash.html,
  // and once loaded, APP_URL) -- e.g. a docs link the web app opens itself.
  win.webContents.on("will-navigate", (event, url) => {
    if (url === APP_URL || url.startsWith(`${APP_URL}/`) || url.startsWith("file://")) return;
    event.preventDefault();
    shell.openExternal(url);
  });
}

function createSplashWindow() {
  splashWin = new BrowserWindow({
    width: 1280,
    height: 860,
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
  splashWin.webContents.once("did-finish-load", () => start());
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

// The whole checking-docker -> ... -> loadURL lifecycle. Re-run wholesale
// on retry: every step is cheap to re-check and re-verifying from the top
// avoids a matrix of "resume from step N" bugs for an uncommon path.
async function start() {
  try {
    progress("Checking Docker…");
    const dockerPath = await dockerMod.findDocker();
    if (!dockerPath) {
      return fail("Docker isn't installed", "The `docker` command wasn't found on PATH.", {
        command: installInstructions(),
      });
    }

    const daemon = await dockerMod.daemonStatus(dockerPath);
    if (daemon === "stopped") {
      return fail("Docker isn't running", "The Docker daemon is installed but not currently running.", {
        buttons: [
          { id: "start-docker", label: "Start Docker" },
          { id: "retry", label: "Retry" },
        ],
      });
    }
    if (daemon === "no-permission") {
      return fail("No permission to use Docker", "Your user account isn't in the `docker` group yet.", {
        command: "sudo usermod -aG docker $USER",
        buttons: [{ id: "retry", label: "Retry (after logging out and back in)" }],
      });
    }

    progress("Checking Docker Compose…");
    if (!(await dockerMod.composeAvailable(dockerPath))) {
      return fail(
        "Docker Compose plugin is missing",
        "`docker compose version` failed. Docker Engine is installed, but the Compose plugin isn't.",
        { command: installInstructions() },
      );
    }

    const gpuInfo = gpuMod.detectHost();
    const resolvedPaths = pathsMod.resolvePaths({
      env: process.env,
      homeDir: os.homedir(),
      // Packaged: workstream 3's electron-builder config copies
      // apps/desktop/resources/* to process.resourcesPath/resources.
      // Unpackaged: that same directory in the checkout -- note this is
      // NOT process.resourcesPath, which in dev points inside Electron's
      // own install, not this repo.
      resourcesDir: app.isPackaged ? path.join(process.resourcesPath, "resources") : path.join(__dirname, "resources"),
    });

    stack = stackMod.createStack({
      docker: dockerPath,
      version: app.getVersion(),
      flavor: gpuInfo.flavor,
      gpu: gpuInfo,
      paths: resolvedPaths,
      dev: DEV,
      repoDir: REPO_DIR,
      run: dockerMod.run,
    });

    progress("Checking port 8000…");
    if (await stack.portInUse()) {
      return fail(
        "Port 8000 is already in use",
        "Something else on this machine is already listening on 127.0.0.1:8000. Stop it, then retry.",
      );
    }

    // From here on we may have touched Docker state (an image pull, a
    // container start), so shutdown must run `down` even if a later step
    // fails.
    stackAttempted = true;

    // Images are versioned with the app, so they're only missing on the
    // first run of a new version (or after someone pruned them).
    if (!DEV && !(await stack.imagesPresent())) {
      await stack.pull((line) => progress(`Downloading Kotoba (first run only)…\n${line}`));
    }

    progress("Starting Kotoba…");
    await stack.up();

    progress("Waiting for Kotoba to answer…");
    if (!(await stack.waitHealthy(120_000))) {
      return fail("Kotoba didn't start within 2 minutes", await stack.logs());
    }

    const win = createAppWindow();
    // The HTTP cache (not storage/localStorage) can hold an index.html
    // from an older release -- the api only started sending no-cache for
    // it later -- and that would run the old UI against the new api.
    await win.webContents.session.clearCache();
    await win.loadURL(APP_URL);
    win.show();
    if (splashWin && !splashWin.isDestroyed()) splashWin.destroy();
    console.log("[kotoba] ready");
  } catch (err) {
    // stack.js's pull/up/down throw with the command's own tail output in
    // the message already, which is exactly what "Show details" wants.
    fail("Something went wrong", err && err.message ? err.message : String(err));
  }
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

// Stop the containers, then really quit. Runs once, however we got here
// (window close, Ctrl-Q, a signal, or the splash "Quit" button).
async function shutdown() {
  if (quitting) return;
  quitting = true;
  console.log("[kotoba] shutting down…");
  if (stackAttempted && stack) {
    console.log("[kotoba] stopping containers…");
    showStoppingOverlay();
    try {
      await stack.down();
      console.log("[kotoba] containers stopped");
    } catch (err) {
      console.error("[kotoba] stack.down() failed:", err);
    }
  }
  app.exit(0);
}

ipcMain.on("kotoba:action", async (_event, id, payload) => {
  switch (id) {
    case "retry":
      start();
      break;
    case "start-docker": {
      progress("Starting Docker…");
      const ok = await dockerMod.startDaemon();
      if (!ok) {
        fail(
          "Couldn't start Docker automatically",
          "The graphical permission prompt was cancelled, or `pkexec` isn't installed. Start Docker yourself (e.g. `sudo systemctl start docker`), then retry.",
        );
        break;
      }
      progress("Waiting for Docker to start…");
      const dockerPath = await dockerMod.findDocker();
      const started = await dockerMod.waitForDaemon(dockerPath, 30_000, (s) => progress(`Waiting for Docker to start… (${s})`));
      if (started) start();
      else fail("Docker still isn't running", "Timed out waiting for the Docker daemon to come up after starting it.");
      break;
    }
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
// unless it's inside $HOME, since that's the only part of the host
// filesystem the api container has mounted (see resources/compose.yml's
// KOTOBA_HOME bind mount).
ipcMain.handle("kotoba:pick-folder", async (event, defaultPath) => {
  let origin;
  try {
    origin = new URL(event.sender.getURL()).origin;
  } catch {
    origin = null;
  }
  if (origin !== "http://127.0.0.1:8000") return null;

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
      detail: `Kotoba can only use folders inside ${home}, since that's what the container has access to.`,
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

  app.whenReady().then(createSplashWindow);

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
