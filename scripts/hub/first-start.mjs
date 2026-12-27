// "First start" on the hub: a worktree's app as a new user meets it, at
// http://first-start.<name>.localhost:7000/, as often as you like.
//
// It is the worktree's own app (the same Vite server) with an api of its own
// on an empty data folder, <state>/<name>/first-start/, so the worktree's
// library and settings stay as they are. What the desktop app does at a first
// start, the hub plays: setup runs in first-start-setup.mjs, /api answers 503
// until it is done (as src/scheme.js does), and first-start.js gives the page
// the desktop's side (`window.kotobaDesktop`) and the buttons to break things.

import fs from "node:fs";
import fsp from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const FAULTS = ["network", "disk", "permission", "other"];

/** `startApi(wt, dataDir)` starts another api for the worktree on
 * wt.ports.firstStart; `copyBooks(wt, dir)` puts the test books in a folder. */
export function createFirstStart({ STATE, log, startProc, stopProc, savePids, waitFor, startApi, copyBooks }) {
  // name -> { setup: bool, status, api, child, run, listeners }
  const starts = new Map();
  const busy = new Map(); // name -> the last begin/reopen/end, so they queue
  const dirOf = (name) => path.join(STATE, name, "first-start");

  function queued(name, fn) {
    const next = (busy.get(name) ?? Promise.resolve()).catch(() => {}).then(fn);
    busy.set(name, next);
    return next;
  }

  const view = (s) => (s.setup ? { setup: true, status: s.status } : { setup: false, status: { phase: "ready" } });
  function tell(s) {
    for (const res of s.listeners) res.write(`data: ${JSON.stringify(view(s))}\n\n`);
  }
  function setStatus(s, status) { s.status = s.returning && status.phase === "progress" ? { ...status, returning: true } : status; tell(s); }

  /** Runs setup from where it is; a newer run makes this one stop talking. */
  function runSetup(wt, s) {
    const id = ++s.run;
    s.setup = true;
    setStatus(s, { phase: "progress", text: "Starting…", fraction: null, detail: "" });
    const child = s.child = startProc(wt.name, "first-start", process.execPath,
      [path.join(HERE, "first-start-setup.mjs"), wt.path, path.join(dirOf(wt.name), "runtime")],
      { cwd: dirOf(wt.name), stdin: "pipe", stdout: "pipe" });
    child.stdin.on("error", () => { /* it just finished */ });
    savePids();
    let rest = "";
    let ended = false; // it said how it went
    child.stdout.setEncoding("utf8");
    child.stdout.on("data", (chunk) => {
      const lines = (rest + chunk).split("\n");
      rest = lines.pop();
      for (const line of lines) {
        if (id !== s.run) return;
        const status = JSON.parse(line);
        if (status.done || status.phase === "error") ended = true;
        if (status.done) finish(wt, s, id).catch((e) => log(`${wt.name}: first start: ${e.message}`));
        else setStatus(s, status);
      }
    });
    child.on("close", () => {
      if (id !== s.run || ended) return;
      hubError(s, "The hub couldn't play the setup", `See the first-start log on the hub's page of ${wt.name}.`);
    });
  }

  function hubError(s, text, advice) {
    setStatus(s, { phase: "error", text, advice, details: "", buttons: [{ id: "retry", label: "Retry" }] });
  }

  /** Someone who updates has books already. */
  async function giveLibrary(wt) {
    const send = async (method, where, body) => {
      const r = await fetch(`http://127.0.0.1:${wt.ports.firstStart}/api/${where}`, { method, headers: { "Content-Type": "application/json" }, body: body && JSON.stringify(body) });
      if (!r.ok) throw new Error(`${where}: ${r.status}`);
    };
    await send("PUT", "settings", { library_folder_path: path.join(dirOf(wt.name), "Books") });
    await send("POST", "library/sync");
  }

  async function finish(wt, s, id) {
    setStatus(s, { phase: "progress", text: "Waiting for Kotoba to answer…", fraction: 1, detail: "" });
    const up = await waitFor(async () => {
      try { return (await fetch(`http://127.0.0.1:${wt.ports.firstStart}/api/health`)).ok; } catch { return false; }
    }, 120_000, s.api);
    if (id !== s.run) return;
    if (!up) return hubError(s, "Kotoba didn't start", `See the first-start-api log on the hub's page of ${wt.name}.`);
    if (s.returning) await giveLibrary(wt).catch((e) => log(`${wt.name}: first start: no library: ${e.message}`));
    if (id !== s.run) return;
    setStatus(s, { phase: "ready", text: "Kotoba is ready", fraction: 1 });
    await new Promise((r) => setTimeout(r, 400)); // as main.js, before it reloads the page
    if (id !== s.run) return;
    s.setup = false;
    tell(s);
  }

  async function stop(name) {
    const s = starts.get(name);
    if (!s) return;
    starts.delete(name);
    s.run++;
    for (const res of s.listeners) res.end();
    await Promise.all([stopProc(s.child), stopProc(s.api)]);
    savePids();
  }

  /** A new user: nothing installed, no library, no settings. `returning`:
   * someone with books, whose update needs new packages. */
  const begin = (wt, returning = false) => queued(wt.name, async () => {
    await stop(wt.name);
    const dir = dirOf(wt.name);
    await fsp.rm(dir, { recursive: true, force: true });
    for (const d of ["data", "Empty folder", "Books"]) await fsp.mkdir(path.join(dir, d), { recursive: true });
    copyBooks(wt, path.join(dir, "Books"));
    const s = { returning, setup: true, status: null, api: null, child: null, run: 0, listeners: new Set() };
    starts.set(wt.name, s);
    s.api = startApi(wt, path.join(dir, "data"));
    runSetup(wt, s);
    log(`${wt.name}: first start`);
  });

  /** The app closed and opened again: setup goes on where it was. */
  const reopen = (wt) => queued(wt.name, async () => {
    const s = starts.get(wt.name);
    if (!s || !s.setup) return;
    s.run++;
    await stopProc(s.child);
    if (s.api.exitCode !== null || s.api.signalCode !== null) s.api = startApi(wt, path.join(dirOf(wt.name), "data"));
    runSetup(wt, s);
  });

  function tellSetup(name, line) {
    const s = starts.get(name);
    if (!s?.setup || s.child.exitCode !== null) throw new Error("setup isn't running now");
    s.child.stdin.write(`${line}\n`);
  }

  function events(req, res, name) {
    const s = starts.get(name);
    res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-store" });
    res.write(`data: ${JSON.stringify(view(s))}\n\n`);
    s.listeners.add(res);
    res.on("close", () => s.listeners.delete(res));
  }

  /** What the stand-in for the system's folder picker offers. */
  function folders(name) {
    const at = (d) => path.join(dirOf(name), d);
    return [
      { label: "A folder with books", note: `${fs.readdirSync(at("Books")).length} test books`, path: at("Books") },
      { label: "An empty folder", note: "someone without books yet", path: at("Empty folder") },
      { label: "A folder that can't be read", note: "a drive that was unplugged", path: at("Unplugged drive") },
    ];
  }

  return {
    begin, reopen, events, folders,
    stop: (name) => queued(name, () => stop(name)),
    has: (name) => starts.has(name),
    inSetup: (name) => starts.get(name)?.setup ?? false,
    skip: (name) => tellSetup(name, "skip"),
    fail(name, fault) {
      if (!FAULTS.includes(fault)) throw new Error("unknown fault");
      tellSetup(name, fault);
    },
    pids: () => [...starts.values()].flatMap((s) => [s.child, s.api]).filter((c) => c?.pid && c.exitCode === null).map((c) => c.pid),
  };
}
