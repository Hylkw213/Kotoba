// The app window's page died (a crash, or the system was out of memory): the
// window would stay open and empty for good, also when Kotoba is started
// again. Loads the page again; one that soon dies again waits for the user,
// so it can't go on forever.
//
// No electron import; the window and the question are injected.
"use strict";

const SOON_MS = 60_000;

/**
 * @param {{ isDestroyed: () => boolean, webContents: any }} win
 * @param {object} deps
 * @param {() => boolean} deps.quitting
 * @param {() => void} deps.died  the page is gone, whatever happens next
 * @param {() => Promise<boolean>} deps.ask  whether to load it once more
 * @param {() => void} deps.quit
 * @param {() => number} [deps.now]
 */
function reloadAfterCrash(win, { quitting, died, ask, quit, now = Date.now }) {
  let last = -Infinity;
  const gone = () => quitting() || win.isDestroyed();
  win.webContents.on("render-process-gone", () => {
    died();
    // Not from within the event: Electron is still cleaning up then.
    setImmediate(async () => {
      if (gone()) return;
      const again = now() - last < SOON_MS;
      if (again && !(await ask())) return quit();
      if (gone()) return;
      last = now();
      win.webContents.reload();
    });
  });
}

module.exports = { reloadAfterCrash, SOON_MS };
