// Downloads the voice and the text models behind the open window (ADR 0058),
// and tells how far that is. A failure never stops the reader: it is said, and
// tried again, by itself when it was the connection.
//
// No electron import; everything is injected, for `node --test`.
"use strict";

const RETRY_MS = 30_000;

/**
 * @param {{
 *   install: (options: { signal: AbortSignal, onProgress: (p: { fraction: number | null, text: string, detail: string }) => void }) => Promise<void>,
 *   done: () => Promise<void> | void,
 *   explain: (err: Error) => { text: string, advice: string, details: string, kind: string },
 *   onStatus: (status: Record<string, any>) => void,
 *   retryMs?: number,
 *   log?: (message: string) => void,
 * }} deps
 * `done`: everything is there: start using it.
 */
function createLaterSetup({ install, done, explain, onStatus, retryMs = RETRY_MS, log = () => {} }) {
  let abort = /** @type {AbortController | null} */ (null);
  let running = Promise.resolve();
  let timer = /** @type {ReturnType<typeof setTimeout> | null} */ (null);
  let stopped = false;

  async function attempt(mine) {
    try {
      await install({
        signal: mine.signal,
        onProgress: (p) => {
          if (!mine.signal.aborted) onStatus({ phase: "progress", ...p });
        },
      });
      if (mine.signal.aborted) return;
      await done();
      if (!mine.signal.aborted) onStatus({ phase: "ready" });
    } catch (err) {
      if (mine.signal.aborted) return;
      log(`setup: ${err.message}`);
      const { text, advice, details, kind } = explain(err);
      const again = kind === "network";
      onStatus({ phase: "error", text, advice, details, retrying: again });
      if (again) timer = setTimeout(start, retryMs);
    } finally {
      if (abort === mine) abort = null;
    }
  }

  function start() {
    if (abort || stopped) return running;
    if (timer) clearTimeout(timer);
    timer = null;
    const mine = new AbortController();
    abort = mine;
    running = attempt(mine);
    return running;
  }

  return {
    /** Also "Try again". */
    start,
    /** Kotoba closes or starts over. What is downloaded stays. */
    async stop() {
      stopped = true;
      if (timer) clearTimeout(timer);
      abort?.abort();
      await running;
    },
  };
}

module.exports = { createLaterSetup };
