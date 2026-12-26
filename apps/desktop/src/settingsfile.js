// The desktop app's own settings.json. Written to a file next to it and
// renamed over it, so a crash or a full disk while saving leaves the old
// settings, not an empty file. No electron import.
"use strict";

const nodeFs = require("node:fs");
const path = require("node:path");

// The settings, or {} for a missing or unusable file: also one that is valid
// JSON but no object ("null"), which would stop the app from starting.
function readSettingsFile(file, fs = nodeFs) {
  try {
    const value = JSON.parse(fs.readFileSync(file, "utf8"));
    return value && typeof value === "object" && !Array.isArray(value) ? value : {};
  } catch {
    return {};
  }
}

function writeSettingsFile(file, settings, fs = nodeFs) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  let target = file;
  try {
    target = fs.realpathSync(file); // keep a symlink (dotfiles) one
  } catch {
    // not there yet
  }
  const tmp = `${target}.tmp`;
  try {
    fs.writeFileSync(tmp, JSON.stringify(settings, null, 2));
    fs.renameSync(tmp, target);
  } catch (err) {
    fs.rmSync(tmp, { force: true });
    throw err;
  }
}

module.exports = { readSettingsFile, writeSettingsFile };
