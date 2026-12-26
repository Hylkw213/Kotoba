// Renderer diagnostics -> <logDir>/renderer.log. A blank window after a
// React error used to leave no trace; this records console warnings and
// errors plus renderer crashes/hangs. Pure formatting and rotation, with fs
// injected; nothing here ever throws.
"use strict";

const path = require("node:path");

const MAX_BYTES = 2 * 1024 * 1024;
const LOG_NAME = "renderer.log";

// console-message's details object carries `level` as a string; a number
// 0..3 (verbose, info, warning, error) is still accepted.
function normalizeLevel(level) {
  if (typeof level === "number") return ["debug", "info", "warning", "error"][level] || "info";
  return String(level || "info");
}

function isLoggable(level) {
  const l = normalizeLevel(level);
  return l === "warning" || l === "error";
}

/** @param {{ now?: Date, level: any, message: any, sourceId?: string, lineNumber?: number }} entry */
function formatLine({ now = new Date(), level, message, sourceId, lineNumber }) {
  const src = sourceId ? ` (${sourceId}${lineNumber ? `:${lineNumber}` : ""})` : "";
  const text = String(message ?? "").replace(/\r?\n/g, "\n    ");
  return `${now.toISOString()} [${normalizeLevel(level).toUpperCase()}] ${text}${src}\n`;
}

// If the log exceeds maxBytes, move it to renderer.log.1 (replacing any
// older copy). Returns true when it rotated.
function rotateIfLarge({ fs, file, maxBytes = MAX_BYTES }) {
  try {
    if (fs.statSync(file).size <= maxBytes) return false;
    fs.renameSync(file, `${file}.1`);
    return true;
  } catch {
    return false;
  }
}

function createRendererLog({ fs, logDir, now = () => new Date(), maxBytes = MAX_BYTES }) {
  const file = path.join(logDir, LOG_NAME);
  try {
    fs.mkdirSync(logDir, { recursive: true });
  } catch {}
  rotateIfLarge({ fs, file, maxBytes });

  function write(line) {
    try {
      fs.appendFileSync(file, line);
    } catch {}
  }
  function event(level, message) {
    write(formatLine({ now: now(), level, message }));
  }

  // Wire a webContents-like emitter. `label` says which window it is.
  function attach(webContents, label) {
    const tag = (m) => `[${label}] ${m}`;
    // One parameter only: Electron (>= 45) warns that the positional
    // console-message arguments are deprecated whenever a listener declares
    // more than the details object.
    webContents.on("console-message", (details) => {
      try {
        if (!details || typeof details !== "object") return;
        if (!isLoggable(details.level)) return;
        write(
          formatLine({
            now: now(),
            level: details.level,
            message: tag(details.message),
            sourceId: details.sourceId,
            lineNumber: details.lineNumber,
          }),
        );
      } catch {}
    });
    webContents.on("render-process-gone", (_e, d) =>
      event("error", tag(`render-process-gone: reason=${d && d.reason} exitCode=${d && d.exitCode}`)),
    );
    webContents.on("unresponsive", () => event("warning", tag("unresponsive")));
    webContents.on("preload-error", (_e, preloadPath, error) =>
      event("error", tag(`preload-error: ${preloadPath}: ${(error && (error.stack || error.message)) || error}`)),
    );
  }

  return { file, attach, event };
}

module.exports = { createRendererLog, formatLine, rotateIfLarge, isLoggable, normalizeLevel, MAX_BYTES, LOG_NAME };
