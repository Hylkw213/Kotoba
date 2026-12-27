// The text models a first start downloads after the Python runtime (main.js's
// prefetch): how far along they are, from what is on disk. They are bigger
// than the CPU runtime's own packages, and huggingface_hub says nothing a
// pipe can read, so the bar used to stand still at 95% for all of it.
// No electron import; `sizeOf` and `pollMs` are injectable for node --test.
"use strict";

const path = require("node:path");
const { createProgressReporter } = require("./progress");
const { dirBytes } = require("./runtime");

// sat-3l-sm's ONNX model, its tokenizer, and NLTK's punkt_tab unpacked.
const MODELS_BYTES = 452e6;
const TEXT = "Downloading text-processing models…";

/** The folders they end up in, `.incomplete` files included. */
function modelDirs(modelsDir) {
  const hub = path.join(modelsDir, "hf", "hub");
  return [path.join(hub, "models--segment-any-text--sat-3l-sm"), path.join(hub, "models--facebookAI--xlm-roberta-base"), path.join(modelsDir, "nltk_data")];
}

/**
 * Runs `download()` and reports on it until it is done: the bar goes from
 * `from` to 1.
 * @template T
 * @param {{ modelsDir: string, download: () => Promise<T>, onProgress: (p: { fraction: number, text: string, detail: string, resumed: boolean }) => void, from?: number, resumed?: boolean, pollMs?: number, sizeOf?: (dir: string) => number, now?: () => number }} options
 * @returns {Promise<T>}
 */
async function trackModels({ modelsDir, download, onProgress, from = 0, resumed = false, pollMs = 500, sizeOf = dirBytes, now = Date.now }) {
  const progress = createProgressReporter((p) => onProgress({ ...p, fraction: from + p.fraction * (1 - from) }), {
    resumed,
    now,
    pythonWeight: 0,
    restWeight: 0,
  });
  const dirs = modelDirs(modelsDir);
  const look = () => progress.bigBytes(Math.min(MODELS_BYTES, dirs.reduce((n, d) => n + sizeOf(d), 0)));
  progress.stage("big", TEXT);
  progress.setBigTotal(MODELS_BYTES);
  look();
  const timer = setInterval(look, pollMs);
  try {
    const result = await download();
    progress.done("big");
    progress.done("finish");
    return result;
  } finally {
    clearInterval(timer);
  }
}

module.exports = { trackModels, MODELS_BYTES };
