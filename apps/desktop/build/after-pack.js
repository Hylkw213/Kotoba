// electron-builder's afterPack hook (electron-builder.yml): on Linux the
// executable becomes build/launcher.sh, which starts Electron under its own
// name plus "-app". Every package is made from this folder, so all get it.
"use strict";

const fs = require("node:fs");
const path = require("node:path");

/** @param {{ electronPlatformName: string, appOutDir: string, packager: { executableName: string } }} context */
module.exports = async function afterPack({ electronPlatformName, appOutDir, packager }) {
  if (electronPlatformName !== "linux") return;
  const exe = path.join(appOutDir, packager.executableName);
  fs.renameSync(exe, `${exe}-app`);
  fs.copyFileSync(path.join(__dirname, "launcher.sh"), exe);
  fs.chmodSync(exe, 0o755);
};
