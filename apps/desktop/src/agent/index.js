// The `kotoba` command for coding agents and scripts (ADR 55). At every start
// the command and its skill are put in place (./install.js) and agent.sock is
// opened (./server.js). Looking things up always works; changing them only
// with {"write": true} in agent.json, next to settings.json. Linux only: on
// Windows the api has no sockets (ADR 37). No `electron` import.
"use strict";

const fs = require("node:fs");

const { createAgentServer } = require("./server");
const { install } = require("./install");

// Read on every request, so a change counts at once. A file of its own that
// Kotoba never writes: a slip while editing it can't cost any settings.
function mayWrite(file) {
  try {
    return JSON.parse(fs.readFileSync(file, "utf8")).write === true;
  } catch {
    return false;
  }
}

/**
 * @param {{
 *   readSettings: () => any, writeSettings: (patch: any) => void, writeFile: string, apiSocket: () => any,
 *   token: string, homeDir: string, envPath?: string, log?: (m: string) => void,
 * }} options `writeFile`: where agent.json is.
 */
function createAgentAccess({ readSettings, writeSettings, writeFile, apiSocket, token, homeDir, envPath = process.env.PATH, log = () => {} }) {
  let server = null;
  let queue = Promise.resolve(); // one start or stop after the other

  const serial = (fn) => {
    const run = queue.then(fn);
    queue = run.then(() => {}, () => {});
    return run;
  };

  function putInPlace(paths) {
    const before = readSettings().agentInstalled;
    const placed = Array.isArray(before) ? before : [];
    const installed = install({ homeDir, ...paths, envPath, placed });
    for (const problem of installed.problems) log(`kotoba command: ${problem}`);
    const now = [...new Set([...placed, ...installed.placed])];
    if (now.length === placed.length) return;
    try {
      writeSettings({ agentInstalled: now });
    } catch (err) {
      log(`couldn't save where the kotoba command is: ${err.message}`);
    }
  }

  const close = async () => {
    if (server) await server.close();
    server = null;
  };

  return {
    // At every start (also a Retry), once the paths and Python are known.
    /** @param {{ base: string, sourceDir: string, python: string, socket: string }} paths */
    start: (paths) =>
      serial(async () => {
        putInPlace(paths);
        await close();
        const next = createAgentServer({ apiSocket, token, mayWrite: () => mayWrite(writeFile), writeFile });
        await next.listen(paths.socket);
        server = next;
      }),
    stop: () => serial(close),
  };
}

module.exports = { createAgentAccess };
