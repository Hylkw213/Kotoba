// Reading Kotoba's releases from GitHub: the shared request and messages of
// the update check (src/updates.js), the version list (src/versions.js) and
// the installer (src/updateinstall.js).
"use strict";

const TIMEOUT_MS = 15 * 1000;
const HEADERS = { "User-Agent": "Kotoba", "Accept-Language": "en" };
const OFFLINE = "Couldn't reach GitHub. Check your internet connection and try again.";
const BUSY = "GitHub isn't answering properly right now. Try again later.";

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
  let res;
  try {
    res = await fetchImpl(url, {
      headers: { ...HEADERS, Accept: accept },
      credentials: "omit",
      cache: "no-store",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  } catch (err) {
    log(`${label}: ${err && err.message}`);
    throw new Error(OFFLINE);
  }
  if (missingOk && res.status === 404) return null;
  const json = res.ok ? await res.json().catch(() => null) : null;
  if (!json) {
    log(`${label}: unusable answer (HTTP ${res.status}) from ${url}`);
    throw new Error(BUSY);
  }
  return json;
}

module.exports = { getGithubJson, HEADERS, OFFLINE, BUSY };
