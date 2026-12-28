// The Python packages voice models need and the small CPU runtime doesn't
// have (runtime.js createModelPackages, ADR 0043). Installed the first time a
// voice model is wanted, before its engine starts. The api hears how far it
// is (PUT /api/engines/packages) and shows it in Settings.
"use strict";

const RETRY_MS = 30_000;
const REPORT_EVERY_MS = 1000;
const FAILED = "Couldn't install what this voice model needs. Check your internet connection and free disk space.";

function createEnginePackages({
  packages, // { isReady, install, downloadMb }, or null: nothing to install
  apiRequest, // ({ method, path, json }) -> { status, body }
  now = Date.now,
  retryMs = RETRY_MS,
  log = /** @type {(message: string) => void} */ (() => {}),
}) {
  let installing = null; // AbortController while they are being installed
  let reportedReady = null; // what the api was last told
  let noInstallUntil = 0;
  let stopped = false;

  async function report(json) {
    const r = await apiRequest({ method: "PUT", path: "/api/engines/packages", json });
    return r.status === 204;
  }

  // Not awaited by ready(): turning the model off again must still be seen.
  async function install() {
    const abort = new AbortController();
    installing = abort;
    const missing = { download_mb: packages.downloadMb };
    let last = 0;
    log("voice models: installing the packages they need");
    try {
      await report({ ...missing, pct: 0 });
      await packages.install({
        signal: abort.signal,
        onProgress: ({ fraction }) => {
          if (now() - last < REPORT_EVERY_MS || abort.signal.aborted) return;
          last = now();
          report({ ...missing, pct: Math.round(fraction * 1000) / 10 }).catch(() => {});
        },
      });
      log("voice models: packages installed");
    } catch (err) {
      const stoppedByUs = abort.signal.aborted;
      if (!stoppedByUs) {
        log(`voice models: couldn't install the packages: ${err.message}`);
        noInstallUntil = now() + retryMs;
      }
      if (!stopped) await report({ ...missing, error: stoppedByUs ? null : FAILED }).catch(() => {});
    } finally {
      installing = null;
      reportedReady = null;
    }
  }

  return {
    // True once they are there. Tells the api when that changes, and starts
    // installing them if a voice model is `wanted`.
    async ready(wanted) {
      if (!packages) return true;
      if (installing) {
        if (!wanted) installing.abort();
        return false;
      }
      const there = packages.isReady();
      if (there !== reportedReady && (there || now() >= noInstallUntil)) {
        if (await report({ download_mb: there ? 0 : packages.downloadMb })) reportedReady = there;
      }
      if (!there && wanted && now() >= noInstallUntil) void install();
      return there;
    },
    stop() {
      stopped = true;
      installing?.abort();
    },
  };
}

module.exports = { createEnginePackages };
