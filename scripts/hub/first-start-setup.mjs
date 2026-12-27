// The desktop app's first-run setup without the download, for the hub's
// "First start" (first-start.mjs). Runs a worktree's own installer
// (apps/desktop/src/runtime.js) with a stand-in for `uv`, so the steps, the
// texts, the progress and the error screens are the ones that worktree has.
//
//   node first-start-setup.mjs <worktree> <runtime folder>
//
// stdout: one status per line, as apps/desktop/main.js sends them to the
// setup popup ({ phase, text, fraction, detail, resumed } or an error's
// { text, detail, advice, details }), and { done: true } at the end.
// stdin, a line each: "skip" finishes at once, a key of FAULTS makes what is
// running now fail that way.

import fs from "node:fs";
import path from "node:path";
import { createInterface } from "node:readline";
import { createRequire } from "node:module";

const [wtPath, baseDir] = process.argv.slice(2);
const require = createRequire(path.join(wtPath, "apps/desktop/main.js"));
const { createRuntime } = require("./src/runtime.js");
const { setupFailScreen } = require("./src/setupfailure.js");
// Not in a worktree from before it: the bar then waits at 95%, as that version's does.
const models = (() => { try { return require("./src/setupmodels.js"); } catch { return null; } })();

// What uv prints when it goes wrong.
const FAULTS = {
  network: "error: Failed to fetch: `https://pypi.org/simple/numpy/`\n  Caused by: Request failed after 3 retries\n  Caused by: dns error: failed to lookup address information: Temporary failure in name resolution",
  disk: "error: Failed to extract archive\n  Caused by: failed to write to file\n  Caused by: No space left on device (os error 28)",
  permission: `error: failed to create directory \`${baseDir}/cache\`\n  Caused by: Permission denied (os error 13)`,
  other: "error: The wheel `spacy-3.8.7` is invalid\n  Caused by: Hash mismatch",
};

const emit = (o) => process.stdout.write(JSON.stringify(o) + "\n");
let fault = null;
let skip = false;
let wake = () => {};
createInterface({ input: process.stdin }).on("line", (line) => {
  if (line === "skip") skip = true;
  else if (Object.hasOwn(FAULTS, line)) fault = line;
  wake();
});

/** Waits, or less when told to skip or fail; false when it should fail. */
async function wait(ms) {
  if (!skip && !fault) {
    await new Promise((resolve) => { const t = setTimeout(resolve, ms); wake = () => { clearTimeout(t); resolve(); }; });
  }
  return !fault;
}
const failed = () => ({ code: 2, out: FAULTS[fault] });
const ok = { code: 0, out: "" };

const lockDir = path.join(wtPath, "apps/desktop/runtime");
const packages = [...fs.readFileSync(path.join(lockDir, "requirements-cpu.txt"), "utf8").matchAll(/^([A-Za-z0-9._-]+)(?:\[[^\]]*\])?==/gm)].map((m) => m[1]);
// As uv printed them for a real install (2026-12-27).
const SIZES = {
  spacy: 33.9, ctranslate2: 27.5, onnxruntime: 26.5, simplemma: 18.1, numpy: 15.0, blis: 13.6, "en-core-web-sm": 12.2, pillow: 6.8,
  lxml: 5.0, uvloop: 4.3, "hf-xet": 4.1, thinc: 4.1, pypdfium2: 3.8, misaki: 3.5, tokenizers: 3.2, "pydantic-core": 2.2, nltk: 1.6,
  sentencepiece: 1.6, soundfile: 1.3, pygments: 1.2, srsly: 1.2,
};
// What an interrupted start had already downloaded, as uv's cache would.
const cacheFile = path.join(baseDir, "cache", "downloaded.json");
const cached = () => { try { return JSON.parse(fs.readFileSync(cacheFile, "utf8")); } catch { return []; } };

/** Stands in for run.js's run(): `uv venv`, `uv pip sync` and the import check. */
async function run(cmd, args, { onLine = () => {} } = {}) {
  if (args[0] === "venv") {
    if (!(await wait(1500))) return failed();
    const python = path.join(args.at(-1), "bin/python");
    fs.mkdirSync(path.dirname(python), { recursive: true });
    fs.writeFileSync(python, "");
    return ok;
  }
  if (args[0] !== "pip") return (await wait(1500)) ? ok : failed();
  onLine(`Resolved ${packages.length} packages in 82ms`);
  const have = cached();
  fs.mkdirSync(path.dirname(cacheFile), { recursive: true });
  // uv names what is over 1 MB, all at once; the rest it leaves out.
  const todo = packages.filter((p) => !have.includes(p));
  for (const name of todo) if (SIZES[name]) onLine(`Downloading ${name} (${SIZES[name]}MiB)`);
  for (const name of todo.sort((a, b) => (SIZES[a] ?? 0) - (SIZES[b] ?? 0))) {
    if (!(await wait(20 + 75 * (SIZES[name] ?? 0)))) return failed();
    if (SIZES[name]) onLine(` Downloaded ${name}`);
    have.push(name);
    fs.writeFileSync(cacheFile, JSON.stringify(have));
  }
  onLine(`Prepared ${packages.length} packages in 9.1s`);
  if (!(await wait(800))) return failed();
  onLine(`Installed ${packages.length} packages in 1.2s`);
  return ok;
}

/** The text models: a file that grows (sparse, so it takes no space). */
const modelsDir = path.join(baseDir, "../models");
async function downloadModels() {
  const blobs = path.join(modelsDir, "hf/hub/models--segment-any-text--sat-3l-sm/blobs");
  fs.mkdirSync(blobs, { recursive: true });
  const file = path.join(blobs, "model.incomplete");
  const size = models?.MODELS_BYTES ?? 0;
  const start = fs.existsSync(file) ? fs.statSync(file).size : 0;
  for (let i = 1; i <= 40; i++) {
    if (!(await wait((8000 * (1 - start / (size || 1))) / 40))) throw new Error(`Downloading the text-processing models failed (exit 1):\n${FAULTS[fault]}`);
    fs.closeSync(fs.openSync(file, "a"));
    fs.truncateSync(file, Math.round(start + ((size - start) * i) / 40));
  }
}

// As main.js: one bar over both.
let share = 0;
let resumed = false;
const where = { dir: baseDir };
try {
  emit({ phase: "progress", text: "Getting ready to download…", fraction: 0, detail: "" });
  const runtime = createRuntime({
    baseDir, lockDir, run,
    flavor: "cpu",
    uv: "uv",
    platform: "linux",
    log: (...a) => console.error(...a),
    fetchImpl: async () => { throw new Error("the hub downloads nothing"); },
    statfs: () => ({ bavail: 1e9, bsize: 4096 }),
  });
  where.needBytes = runtime.setupBytes;
  if (!runtime.isReady()) {
    await runtime.install({
      afterBytes: models?.MODELS_BYTES,
      onProgress: (p) => {
        share = models ? p.fraction : p.fraction * 0.95;
        resumed = p.resumed;
        emit({ phase: "progress", ...p, fraction: share });
      },
    });
  }
  if (models) await models.trackModels({ modelsDir, from: share, resumed, download: downloadModels, onProgress: (p) => emit({ phase: "progress", ...p }) });
  else {
    emit({ phase: "progress", text: "Downloading text-processing models…", fraction: 0.95, detail: "" });
    await downloadModels();
  }
  emit({ done: true });
} catch (err) {
  const { text, detail, advice, details } = setupFailScreen(err, where);
  emit({ phase: "error", text, detail, advice, details, buttons: [{ id: "retry", label: "Retry" }, { id: "quit", label: "Quit" }] });
}
process.exit(0);
