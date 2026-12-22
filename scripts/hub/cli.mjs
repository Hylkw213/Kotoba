// `scripts/hub/hub`: how an agent puts its worktree in front of the
// maintainer for testing. Run it from inside the worktree.
//
//   hub up --title "…" --summary "…" --test "step" [--test "step" …] [--issue N]
//        Starts the hub if it isn't running, saves the brief (what this
//        worktree is, what changed, what to try), starts the worktree and
//        prints its address once it answers.
//   hub note …same flags…    Updates the brief without starting anything.
//   hub status               This worktree's state, brief and verdict.
//   hub feedback [--wait]    The maintainer's verdict on the current brief;
//                            --wait blocks until there is one (exit 0 = good,
//                            3 = needs work).
//   hub down                 Stops this worktree.
//   hub list                 Every worktree, one line each.
//   hub serve                Runs the hub in the foreground (what `just hub` does).

import { spawn } from "node:child_process";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PORT = Number(process.env.KOTOBA_HUB_PORT || 7000);
const BASE = `http://127.0.0.1:${PORT}`;
const STATE = path.join(process.env.XDG_STATE_HOME || path.join(os.homedir(), ".local/state"), "kotoba-hub");

const USAGE = `usage: scripts/hub/hub <command>, from inside a Kotoba worktree

  up --title T --summary S --test STEP [--test STEP ...] [--issue N]
                 start the hub if needed, save this worktree's brief, start it,
                 print its address
  note ...       the same flags: update the brief, start nothing
  status         this worktree's state, brief and the maintainer's verdict
  feedback [--wait]
                 the verdict on the current brief (--wait: until there is one;
                 exit 0 good, 3 needs work, 4 none yet)
  down           stop this worktree
  list           every worktree
  serve          run the hub in the foreground

--title    one line: what this version is ("Player bar: grouped controls")
--summary  what changed and why, in a few sentences, for someone who hasn't
           read the code
--test     one thing to try and what should happen; repeat for each step`;

function parseArgs(argv) {
  const out = { _: [], test: [] };
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === "-h" || a === "--help") out.help = true;
    else if (a === "--wait") out.wait = true;
    else if (a.startsWith("--")) {
      const [k, inline] = a.slice(2).split(/=(.*)/s);
      const v = inline ?? argv[++i];
      if (v === undefined) throw new Error(`${a} needs a value`);
      if (k === "test") out.test.push(v);
      else if (["title", "summary", "issue"].includes(k)) out[k] = v;
      else throw new Error(`unknown option ${a}`);
    } else out._.push(a);
  }
  return out;
}

async function call(method, p, body) {
  const r = await fetch(BASE + p, {
    method,
    headers: body ? { "Content-Type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error || `${r.status} ${r.statusText}`);
  return j;
}

const up = async () => { try { await fetch(`${BASE}/api/engine`); return true; } catch { return false; } };

/** Starts the hub in the background (log: <state>/hub.log) unless it runs. */
async function ensureHub() {
  if (await up()) return;
  fs.mkdirSync(STATE, { recursive: true });
  const out = fs.openSync(path.join(STATE, "hub.log"), "a");
  const child = spawn(process.execPath, [path.join(HERE, "hub.mjs")], { detached: true, stdio: ["ignore", out, out] });
  child.unref();
  process.stderr.write(`hub: started the hub (log: ${path.join(STATE, "hub.log")})\n`);
  for (let i = 0; i < 50; i++) {
    await new Promise((r) => setTimeout(r, 200));
    if (await up()) return;
  }
  throw new Error(`the hub didn't come up: see ${path.join(STATE, "hub.log")}`);
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function myName() {
  const list = await call("GET", "/api/worktrees");
  const cwd = fs.realpathSync(process.cwd());
  const hit = list.filter((w) => cwd === w.path || cwd.startsWith(w.path + "/")).sort((a, b) => b.path.length - a.path.length)[0];
  if (!hit) throw new Error(`${cwd} isn't in a Kotoba worktree`);
  return hit.name;
}

function printBrief(s) {
  const b = s.brief;
  console.log(`${s.name}: ${s.status}${s.step ? ` (${s.step})` : ""}${s.error ? ` — ${s.error}` : ""}`);
  console.log(`  ${s.url}`);
  if (!b) { console.log("  no brief: run `scripts/hub/hub up --title … --summary … --test …`"); return; }
  console.log(`  ${b.title}`);
  const fb = b.feedback;
  if (s.testState === "ready") console.log("  waiting for the maintainer's verdict");
  else if (fb) console.log(`  verdict: ${fb.verdict}${fb.note ? `\n  note: ${fb.note.replace(/\n/g, "\n        ")}` : ""}`);
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const cmd = args._[0];
  if (args.help || !cmd) { console.log(USAGE); return 0; }
  if (cmd === "serve") {
    const child = spawn(process.execPath, [path.join(HERE, "hub.mjs"), ...process.argv.slice(3)], { stdio: "inherit" });
    for (const sig of ["SIGINT", "SIGTERM", "SIGHUP"]) process.on(sig, () => child.kill(sig));
    return new Promise((r) => child.on("exit", (code) => r(code ?? 0)));
  }
  await ensureHub();

  if (cmd === "up" || cmd === "note") {
    const reg = await call("POST", "/api/register", {
      path: fs.realpathSync(process.cwd()), title: args.title, summary: args.summary, test: args.test, issue: args.issue, start: cmd === "up",
    });
    if (cmd === "note") { console.log(`brief saved: ${reg.hub}`); return 0; }
    process.stderr.write(`hub: starting ${reg.name}`);
    for (let i = 0; i < 600; i++) {
      const s = await call("GET", `/api/worktrees/${reg.name}/brief`);
      if (s.status === "running") break;
      if (s.status === "failed") { process.stderr.write("\n"); throw new Error(`${reg.name} didn't start: ${s.error}`); }
      if (i % 5 === 0) process.stderr.write(".");
      await sleep(1000);
    }
    process.stderr.write("\n");
    console.log(`${reg.name} is up: ${reg.url}`);
    console.log(`brief and verdict: ${reg.hub}`);
    return 0;
  }

  if (cmd === "list") {
    for (const w of await call("GET", "/api/worktrees")) {
      console.log(`${w.status.padEnd(8)} ${w.name.padEnd(24)} ${w.brief?.title || w.session?.title || w.lastCommit || ""}`);
    }
    return 0;
  }

  const name = await myName();
  if (cmd === "down") { await call("POST", `/api/worktrees/${name}/stop`); console.log(`${name} stopped`); return 0; }
  if (cmd === "status") { printBrief(await call("GET", `/api/worktrees/${name}/brief`)); return 0; }
  if (cmd === "feedback") {
    for (;;) {
      const s = await call("GET", `/api/worktrees/${name}/brief`);
      if (s.testState === "good" || s.testState === "needs-work") {
        console.log(`verdict: ${s.brief.feedback.verdict}`);
        const tried = s.brief.feedback.tried;
        if (tried) console.log(`steps tried: ${tried.length} of ${s.brief.test.length}${tried.length < s.brief.test.length ? ` (not tried: ${s.brief.test.map((_, i) => i + 1).filter((n) => !tried.includes(n - 1)).join(", ")})` : ""}`);
        if (s.brief.feedback.note) console.log(s.brief.feedback.note);
        return s.testState === "good" ? 0 : 3;
      }
      if (!args.wait) { console.log(s.brief ? "no verdict yet" : "no brief yet"); return 4; }
      await sleep(5000);
    }
  }
  throw new Error(`unknown command ${cmd}\n\n${USAGE}`);
}

main().then((code) => process.exit(code), (e) => { console.error(`hub: ${e.message}`); process.exit(1); });
