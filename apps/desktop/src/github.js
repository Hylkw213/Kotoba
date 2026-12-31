// Reading Kotoba's releases from GitHub: the shared request and messages of
// the update check (src/updates.js), the version list (src/versions.js) and
// the installer (src/updateinstall.js).
"use strict";

const REPO = "Hylkw213/Kotoba";
const TIMEOUT_MS = 15 * 1000;
const AGAIN_MS = 1000;
const HEADERS = { "User-Agent": "Kotoba", "Accept-Language": "en" };
const OFFLINE = "Couldn't reach GitHub. Check your internet connection and try again.";
const BUSY = "GitHub isn't answering properly right now. Try again later.";

// GitHub answers only so many anonymous questions an hour for one internet
// address, which a VPN or an office shares. It says until when.
function limited(res) {
  const header = (name) => (res.headers && res.headers.get(name)) || "";
  const wait = Number(header("retry-after")) * 1000 || (header("x-ratelimit-remaining") === "0" ? Number(header("x-ratelimit-reset")) * 1000 - Date.now() : 0);
  if (![403, 429].includes(res.status) || !(wait > 0)) return null;
  const minutes = Math.min(60, Math.ceil(wait / 60_000));
  return `GitHub gets too many requests from your internet connection (a VPN shares one with others). Try again in ${minutes === 1 ? "a minute" : `${minutes} minutes`}.`;
}

// A test build's version: X.Y.Z-dev.N.
const isTestVersion = (version) => /^\d+\.\d+\.\d+-dev\.\d+$/.test(String(version || ""));

// The tag a version is published under. Every test build is a pre-release of
// its own (ADR 51), not under a v* tag: those can never be deleted, and old
// test builds are.
const releaseTag = (version) => (isTestVersion(version) ? `test-${version}` : `v${version}`);

/**
 * GETs JSON from GitHub, uncached and without cookies. Throws an Error with
 * OFFLINE when it can't be reached and BUSY when the answer isn't usable JSON.
 * @param {(url: string, opts: any) => Promise<any>} fetchImpl
 * @param {string} url
 * @param {string} accept  the Accept header
 * @param {{ missingOk?: boolean, log?: (message: string) => void, label?: string }} [opts]
 *   missingOk: a 404 is an answer (no such file) and resolves to null;
 *   label: what the log lines start with.
 * @returns {Promise<any>}
 */
async function getGithubJson(fetchImpl, url, accept, { missingOk = false, log = () => {}, label = "github" } = {}) {
  const ask = () =>
    fetchImpl(url, {
      headers: { ...HEADERS, Accept: accept },
      credentials: "omit",
      cache: "no-store",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  let res;
  try {
    res = await ask();
    // A server of GitHub's that was out for a moment: once more.
    if (res.status >= 500) {
      await new Promise((r) => setTimeout(r, AGAIN_MS));
      res = await ask();
    }
  } catch (err) {
    log(`${label}: ${err && err.message}`);
    throw new Error(OFFLINE);
  }
  if (missingOk && res.status === 404) return null;
  const json = res.ok ? await res.json().catch(() => null) : null;
  if (!json) {
    log(`${label}: unusable answer (HTTP ${res.status}) from ${url}`);
    throw new Error(limited(res) || BUSY);
  }
  return json;
}

module.exports = { REPO, isTestVersion, releaseTag, getGithubJson, HEADERS, AGAIN_MS, OFFLINE, BUSY };
