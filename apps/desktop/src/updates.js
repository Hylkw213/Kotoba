// "Check for updates" (ADR 0039). Kotoba promises no network use after
// setup, so nothing here runs by itself unless the user turned the weekly
// check on (Settings -> General, off by default); the button checks once.
//
// One anonymous GET to GitHub's API for this repo's latest release: no
// cookies, and a User-Agent that says "Kotoba" and nothing else (not the
// version, the system or anything about the user). GitHub does see the
// computer's IP address, like any site. The check itself downloads nothing:
// the user gets the release notes and, on an AppImage or Windows install, an
// Install button (src/updateinstall.js, ADR 0047); otherwise a link.
//
// No electron import; fetch, settings, clock and timers are injected.
"use strict";

const fs = require("node:fs");
const path = require("node:path");

const REPO = "Hylkw213/Kotoba";
// GitHub leaves drafts and pre-releases (our `latest-build`) out of this one.
const LATEST_URL = `https://api.github.com/repos/${REPO}/releases/latest`;
// The test builds channel (#321, off by default and hidden under Advanced):
// the `latest-build` pre-release, rebuilt from main, versioned
// X.Y.Z-dev.N in its release.json (#318). Only asked for while it is on.
const TEST_TAG = "latest-build";
const TEST_MANIFEST_URL = `https://github.com/${REPO}/releases/download/${TEST_TAG}/release.json`;
const TEST_NOTES = "A test build of what's coming next, made from the newest changes. Less tested than a release: it can change the library's format before a release does.";
const WEEK_MS = 7 * 24 * 3600 * 1000;
// How often an open app looks whether a week has passed (no network), and so
// also how soon a weekly check that found no connection is tried again.
const TICK_MS = 6 * 3600 * 1000;
// Out of the way of startup.
const FIRST_TICK_MS = 30 * 1000;
const TIMEOUT_MS = 15 * 1000;

const OFFLINE = "Couldn't reach GitHub. Check your internet connection and try again.";
const BUSY = "GitHub isn't answering properly right now. Try again later.";

// [major, minor, patch], or null for anything that isn't a plain version
// ("latest-build", "v1.0.0-rc.1").
function parseVersion(text) {
  const m = /^v?(\d+)\.(\d+)\.(\d+)$/.exec(String(text || ""));
  return m ? m.slice(1).map(Number) : null;
}

// [major, minor, patch, dev] for a release ("1.2.0", dev null) or a test
// build ("1.2.0-dev.5"); null for anything else.
function parseAnyVersion(text) {
  const m = /^v?(\d+)\.(\d+)\.(\d+)(?:-dev\.(\d+))?$/.exec(String(text || ""));
  return m ? [Number(m[1]), Number(m[2]), Number(m[3]), m[4] === undefined ? null : Number(m[4])] : null;
}

const isTestVersion = (text) => !!parseAnyVersion(text) && parseAnyVersion(text)[3] !== null;

// A test build comes before its release: 1.0.0 < 1.1.0-dev.5 < 1.1.0-dev.6 < 1.1.0.
function isNewer(candidate, current) {
  const a = parseAnyVersion(candidate);
  const b = parseAnyVersion(current);
  if (!a || !b) return false;
  for (let i = 0; i < 3; i++) if (a[i] !== b[i]) return a[i] > b[i];
  if (a[3] === b[3]) return false;
  if (a[3] === null) return true;
  if (b[3] === null) return false;
  return a[3] > b[3];
}

// latest-build's release.json as a found version, or null when it isn't a
// test build's. The link is built here.
function parseTestBuild(json) {
  if (!json || typeof json !== "object" || !isTestVersion(json.version)) return null;
  return {
    version: json.version,
    url: `https://github.com/${REPO}/releases/tag/${TEST_TAG}`,
    notes: TEST_NOTES,
    testBuild: true,
  };
}

// CHANGELOG.md's markdown as readable plain text: no checksums (the release
// job appends them), no markup, hard-wrapped lines joined again.
function plainNotes(body) {
  const text = String(body || "")
    .replace(/\r\n/g, "\n")
    .split(/^### SHA-256\s*$/m)[0]
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1")
    .replace(/\*\*|`/g, "");
  const out = [];
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    const heading = /^#+\s+(.*)$/.exec(line);
    const bullet = /^[-*]\s+(.*)$/.exec(line);
    const last = out[out.length - 1];
    if (heading) out.push("", heading[1], "");
    else if (bullet) out.push(`• ${bullet[1]}`);
    else if (line && last) out[out.length - 1] = `${last} ${line}`;
    else out.push(line);
  }
  return out.join("\n").replace(/\n{3,}/g, "\n\n").trim().slice(0, 20_000);
}

// The release as the settings page shows it, or null if it isn't a
// published plain version. The link is built here, not taken from the answer.
function parseRelease(json) {
  if (!json || typeof json !== "object" || json.draft || json.prerelease) return null;
  if (!parseVersion(json.tag_name)) return null;
  return {
    version: json.tag_name.replace(/^v/, ""),
    url: `https://github.com/${REPO}/releases/tag/${json.tag_name}`,
    notes: plainNotes(json.body),
  };
}

// "aur" when the AUR package installed this copy (packaging/aur/PKGBUILD
// writes the marker): pacman owns the files, so the user updates there.
function installedBy(resourcesPath) {
  try {
    return fs.readFileSync(path.join(resourcesPath, "package-type"), "utf8").trim() === "aur" ? "aur" : null;
  } catch {
    return null;
  }
}

// `onFound(release)`: a weekly check (never the button) found a new version.
// settings.json keeps { updates: { weekly, checkedAt, latest, testBuilds,
// latestTest } }.
function createUpdates({
  fetch,
  readSettings,
  writeSettings,
  currentVersion,
  packageManager = null,
  // src/updateinstall.js's installer, when this install can update itself.
  installer = /** @type {{ state: () => any } | null} */ (null),
  onFound = /** @type {(release: any) => void} */ (() => {}),
  log = /** @type {(message: string) => void} */ (() => {}),
  now = Date.now,
  setTimer = setTimeout,
  clearTimer = clearTimeout,
}) {
  let timer = null;
  let running = false;
  let inFlight = null;

  function saved() {
    const u = readSettings().updates;
    return u && typeof u === "object" ? u : {};
  }
  const save = (patch) => writeSettings({ updates: { ...saved(), ...patch } });
  const weekly = () => saved().weekly === true;
  const testBuilds = () => saved().testBuilds === true;

  function state() {
    const { checkedAt, latest, latestTest } = saved();
    // Gone by itself once that version is installed. A test build only
    // while the switch is on, and only when it is newer than the release.
    let available = latest && isNewer(latest.version, currentVersion) ? latest : null;
    if (testBuilds() && latestTest && isNewer(latestTest.version, currentVersion) && (!available || isNewer(latestTest.version, available.version)))
      available = latestTest;
    return {
      currentVersion,
      isTestBuild: isTestVersion(currentVersion),
      weekly: weekly(),
      testBuilds: testBuilds(),
      checkedAt: typeof checkedAt === "number" ? checkedAt : null,
      available,
      packageManager,
      install: installer ? installer.state() : null,
    };
  }

  // `missingOk`: a 404 is an answer (no such file), not a failure.
  async function getJson(url, accept, missingOk = false) {
    let res;
    try {
      res = await fetch(url, {
        headers: { Accept: accept, "User-Agent": "Kotoba", "Accept-Language": "en" },
        credentials: "omit",
        cache: "no-store",
        signal: AbortSignal.timeout(TIMEOUT_MS),
      });
    } catch (err) {
      log(`update check failed: ${err && err.message}`);
      throw new Error(OFFLINE);
    }
    if (missingOk && res.status === 404) return null;
    let json = null;
    if (res.ok) json = await res.json().catch(() => null);
    if (!json) {
      log(`update check: unusable answer (HTTP ${res.status})`);
      throw new Error(BUSY);
    }
    return json;
  }

  async function request() {
    const latest = parseRelease(await getJson(LATEST_URL, "application/vnd.github+json"));
    // The test build only while the switch is on: off, no request is made.
    const latestTest = testBuilds() ? parseTestBuild(await getJson(TEST_MANIFEST_URL, "application/json", true)) : null;
    save({ checkedAt: now(), latest, latestTest });
    return state();
  }

  // The button. Two presses share one request.
  function check() {
    if (!inFlight) {
      inFlight = request().finally(() => {
        inFlight = null;
      });
    }
    return inFlight;
  }

  function due() {
    const { checkedAt } = saved();
    // A time in the future means the clock was wrong then.
    return typeof checkedAt !== "number" || checkedAt > now() || now() - checkedAt >= WEEK_MS;
  }

  function schedule(ms) {
    if (timer) clearTimer(timer);
    timer = null;
    if (running && weekly()) timer = setTimer(tick, ms);
  }

  async function tick() {
    timer = null;
    if (!running || !weekly()) return;
    if (due()) {
      try {
        const { available } = await check();
        if (available && running) onFound(available);
      } catch {
        // No connection: quietly try again at the next tick.
      }
    }
    schedule(TICK_MS);
  }

  return {
    state,
    check,
    setWeekly(on) {
      save({ weekly: on === true });
      schedule(0);
      return state();
    },
    // Off only hides test builds again: nothing is downgraded.
    setTestBuilds(on) {
      save({ testBuilds: on === true, ...(on === true ? {} : { latestTest: null }) });
      return state();
    },
    start() {
      running = true;
      schedule(FIRST_TICK_MS);
    },
    stop() {
      running = false;
      schedule(0);
    },
  };
}

module.exports = {
  createUpdates,
  parseVersion,
  parseAnyVersion,
  isNewer,
  isTestVersion,
  plainNotes,
  parseRelease,
  parseTestBuild,
  installedBy,
  LATEST_URL,
  TEST_MANIFEST_URL,
  TEST_TAG,
  WEEK_MS,
};
