// "Open log folder" for the web app's Queue details dialog. The renderer
// sends no path: only the log directory the main process already knows is
// ever opened (via shell.openPath), and only for the loaded Kotoba app.
"use strict";

// Resolves to "" on success, else a short error message (shell.openPath's
// own convention), so the renderer can show something.
async function openLogFolder({ senderUrl, appUrl, logDir, isAppUrl, openPath, mkdir }) {
  if (!isAppUrl(senderUrl, appUrl)) return "not allowed";
  try {
    mkdir?.(logDir);
  } catch {
    /* openPath reports the real problem */
  }
  return (await openPath(logDir)) || "";
}

module.exports = { openLogFolder };
