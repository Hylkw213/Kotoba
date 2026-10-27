// Child-process helpers shared by src/runtime.js and src/hostdeps.js. No
// `electron` import -- this runs under plain `node --test`.
"use strict";

const { spawn } = require("node:child_process");
const fs = require("node:fs/promises");
const { constants: fsConstants } = require("node:fs");
const path = require("node:path");

// Spawns `cmd args`, streaming combined stdout+stderr lines to `onLine` as
// they arrive (uv's progress output is line-oriented but not always
// newline-terminated between flushes) while also collecting the full
// output for error messages. Never rejects -- a spawn error (e.g. the
// binary doesn't exist) resolves like a failed process instead, so callers
// have one code path for "ran and failed" and "couldn't run at all".
function run(cmd, args, { env, cwd, onLine } = {}) {
  return new Promise((resolve) => {
    let child;
    try {
      child = spawn(cmd, args, {
        cwd,
        env: env ? { ...process.env, ...env } : process.env,
      });
    } catch (err) {
      resolve({ code: -1, out: String(err) });
      return;
    }

    let out = "";
    let buf = "";
    const onData = (chunk) => {
      const text = chunk.toString();
      out += text;
      if (!onLine) return;
      buf += text;
      const lines = buf.split(/\r?\n/);
      buf = lines.pop();
      for (const line of lines) onLine(line);
    };
    child.stdout.on("data", onData);
    child.stderr.on("data", onData);
    child.on("error", (err) => resolve({ code: -1, out: out + String(err) }));
    child.on("close", (code) => {
      if (onLine && buf) onLine(buf);
      resolve({ code, out });
    });
  });
}

// Absolute path of `name` on PATH, or null. Scans PATH directly (rather
// than shelling out to `which`, which isn't guaranteed present on a
// minimal distro).
async function which(name, envPath = process.env.PATH) {
  for (const dir of (envPath || "").split(path.delimiter)) {
    if (!dir) continue;
    const candidate = path.join(dir, name);
    try {
      await fs.access(candidate, fsConstants.X_OK);
      return candidate;
    } catch {
      // not here -- keep looking
    }
  }
  return null;
}

module.exports = { run, which };
