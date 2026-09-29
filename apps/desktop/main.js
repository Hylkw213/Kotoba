// Kotoba desktop launcher (proof of concept).
//
// Opening the app starts the Docker stack and shows Kotoba in this window;
// closing the window stops the stack again, so nothing keeps running in
// the background. The UI is the normal web app served by the api container
// -- this file only manages the containers and the window.
//
// POC limits: it runs the images already built from this checkout (`just
// up` once first), and finds the checkout at ../.. from here.
const { app, BrowserWindow, dialog } = require("electron");
const { spawn } = require("node:child_process");
const path = require("node:path");

const REPO_DIR = path.resolve(__dirname, "..", "..");
const APP_URL = "http://127.0.0.1:8000";
const SERVICES = ["api", "engine-kokoro"];

let win = null;
let stackStarted = false;
let quitting = false;

// Run a command in the checkout; resolves with {code, out}.
function run(cmd, args, env = {}) {
  return new Promise((resolve) => {
    const child = spawn(cmd, args, {
      cwd: REPO_DIR,
      env: { ...process.env, ...env },
    });
    let out = "";
    child.stdout.on("data", (d) => (out += d));
    child.stderr.on("data", (d) => (out += d));
    child.on("error", (e) => resolve({ code: -1, out: String(e) }));
    child.on("close", (code) => resolve({ code, out }));
  });
}

function status(text) {
  if (win && !win.isDestroyed()) {
    win.webContents
      .executeJavaScript(`document.getElementById("status").textContent = ${JSON.stringify(text)}`)
      .catch(() => {});
  }
}

async function waitForApi(timeoutMs) {
  const until = Date.now() + timeoutMs;
  while (Date.now() < until) {
    try {
      const res = await fetch(`${APP_URL}/api/health`);
      if (res.ok) return true;
    } catch {
      // not up yet
    }
    await new Promise((r) => setTimeout(r, 500));
  }
  return false;
}

async function fail(message, detail) {
  await dialog.showMessageBox({ type: "error", message, detail: detail?.slice(-2000) });
  await shutdown();
}

async function start() {
  status("Checking Docker…");
  const docker = await run("docker", ["info"]);
  if (docker.code !== 0) {
    return fail(
      "Docker isn't running",
      "Start Docker (Docker Desktop on Mac/Windows), then open Kotoba again.\n\n" + docker.out,
    );
  }

  status("Starting Kotoba…");
  const t0 = Date.now();
  stackStarted = true;
  const up = await run("docker", ["compose", "up", "-d", "--no-build", ...SERVICES], {
    // Only the one Kokoro container started above, not engines.yaml's pool.
    ENGINE_URLS_KOKORO: "http://engine-kokoro:8101",
  });
  if (up.code !== 0) return fail("Couldn't start Kotoba's containers", up.out);

  status("Waiting for Kotoba to answer…");
  if (!(await waitForApi(120_000))) {
    return fail("Kotoba didn't start within 2 minutes", (await run("docker", ["compose", "logs", "--tail", "40", "api"])).out);
  }
  console.log(`[kotoba] ready in ${((Date.now() - t0) / 1000).toFixed(1)}s`);
  await win.loadURL(APP_URL);
}

// Stop the containers, then really quit. Runs once, however we got here.
async function shutdown() {
  if (quitting) return;
  quitting = true;
  if (stackStarted) {
    console.log("[kotoba] stopping containers…");
    const down = await run("docker", ["compose", "down"]);
    console.log(`[kotoba] docker compose down exited ${down.code}`);
  }
  app.exit(0);
}

function createWindow() {
  win = new BrowserWindow({
    width: 1280,
    height: 860,
    title: "Kotoba",
    backgroundColor: "#111418",
    autoHideMenuBar: true,
  });
  win.loadFile(path.join(__dirname, "splash.html"));
  // External links open in the normal browser, not in this window.
  win.webContents.setWindowOpenHandler(({ url }) => {
    require("electron").shell.openExternal(url);
    return { action: "deny" };
  });
  win.webContents.once("did-finish-load", start);
}

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", () => {
    if (win) {
      if (win.isMinimized()) win.restore();
      win.focus();
    }
  });

  app.whenReady().then(createWindow);

  // Closing the window (or Cmd-Q, or Ctrl-C in the terminal) = stop everything.
  app.on("window-all-closed", shutdown);
  app.on("before-quit", (e) => {
    if (!quitting) {
      e.preventDefault();
      shutdown();
    }
  });
  for (const sig of ["SIGINT", "SIGTERM", "SIGHUP"]) process.on(sig, shutdown);
}
