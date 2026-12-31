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
const { REPO, getGithubJson, isTestVersion, releaseTag } = require("./github");

// GitHub leaves drafts and pre-releases (our test builds) out of this one.
const LATEST_URL = `https://api.github.com/repos/${REPO}/releases/latest`;
// The test builds channel (#321, off by default and hidden under Advanced):
// each one is a pre-release of its own, tagged test-X.Y.Z-dev.N and built
// from `dev` every night something changed (ADR 51). The newest releases of
// any kind: asked for while the switch is on, and otherwise only once a new
// release was found, for the notes of the ones the user skipped.
const LIST_URL = `https://api.github.com/repos/${REPO}/releases?per_page=30`;
const DAY_MS = 24 * 3600 * 1000;
const WEEK_MS = 7 * DAY_MS;
// How often an open app looks whether a week has passed (no network). Timers
// stand still while the computer sleeps, so not much longer than this: on a
// laptop six hours of being awake can be days.
const TICK_MS = 3600 * 1000;
const RETRY_MAX_MS = 6 * 3600 * 1000;
// How soon an automatic check that failed is tried again, twice as long each
// time up to RETRY_MAX_MS: right after the computer woke up there is often no
// connection yet, and Kotoba may be closed again long before six hours.
const RETRY_MS = 2 * 60 * 1000;
// A daily check counts as due a bit early, or opening Kotoba at the same time
// every day would skip every other day.
const DAILY_MS = 20 * 3600 * 1000;
// Out of the way of startup.
const FIRST_TICK_MS = 30 * 1000;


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

// The test builds in GitHub's list of releases, newest first: published
// pre-releases tagged test-X.Y.Z-dev.N that carry a release.json.
function parseTestBuilds(json) {
  if (!Array.isArray(json)) return [];
  const out = [];
  for (const r of json) {
    if (!r || typeof r !== "object" || r.draft || !r.prerelease) continue;
    const version = String(r.tag_name || "").replace(/^test-/, "");
    if (!isTestVersion(version) || r.tag_name !== releaseTag(version)) continue;
    if (!Array.isArray(r.assets) || !r.assets.some((a) => a && a.name === "release.json")) continue;
    out.push({
      version,
      url: `https://github.com/${REPO}/releases/tag/${r.tag_name}`,
      notes: plainNotes(r.body),
      testBuild: true,
    });
  }
  return out.sort((a, b) => (isNewer(a.version, b.version) ? -1 : 1));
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
  return out.join("\n").replace(/\n{3,}/g, "\n\n").trim().slice(0, NOTES_MAX);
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

const NOTES_MAX = 20_000;
const LAST_BUILD = "Since the last test build"; // scripts/publish-test-build.sh

// What is new between this copy and `target`, from GitHub's list of
// releases: also of the versions in between, which the user never had.
// Null when the list doesn't say (then target's own notes do).
function notesSince(json, target, currentVersion) {
  if (!Array.isArray(json)) return null;
  const between = json
    .filter((r) => r && typeof r === "object" && !r.draft)
    .map((r) => ({ version: String(r.tag_name || "").replace(/^(test-|v)/, ""), tag: r.tag_name, body: String(r.body || "").replace(/\r\n/g, "\n") }))
    .filter((r) => parseAnyVersion(r.version) && r.tag === releaseTag(r.version))
    .filter((r) => !isNewer(r.version, target) && !isNewer(currentVersion, r.version))
    .sort((a, b) => (isNewer(a.version, b.version) ? -1 : 1));
  const newer = between.filter((r) => r.version !== currentVersion);
  const releases = newer.filter((r) => !isTestVersion(r.version)).map((r) => `Kotoba ${r.version}\n\n${plainNotes(r.body)}`);
  if (!isTestVersion(target)) return releases.length > 1 ? releases.join("\n\n").slice(0, NOTES_MAX) : null;

  const build = newer.find((r) => r.version === target);
  if (!build) return null;
  const sections = (body) => body.split(/^(?=### )/m);
  const isLast = (s) => s.startsWith(`### ${LAST_BUILD}\n`);
  // From one test build to another: every build's own changes, if the list
  // still goes back to this copy.
  const builds = newer.filter((r) => isTestVersion(r.version));
  const changes = builds.map((r) => sections(r.body).find(isLast));
  if (isTestVersion(currentVersion) && between.length > newer.length && changes.every(Boolean)) {
    const lines = new Set(changes.flatMap((s) => String(s).split("\n").filter((l) => l.startsWith("- "))));
    return plainNotes(`${sections(build.body)[0]}\n### Since your version (${currentVersion})\n\n${[...lines].join("\n")}`);
  }
  // From a release (or a test build long gone): everything since the last
  // release, and the releases in between.
  const all = plainNotes(sections(build.body).filter((s) => !isLast(s)).join(""));
  return [all, ...releases].join("\n\n").slice(0, NOTES_MAX);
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
// latestTest, notified, skipped } }.
function createUpdates({
  fetch,
  readSettings,
  writeSettings,
  currentVersion,
  packageManager = null,
  // src/updateinstall.js's installer, when this install can update itself.
  installer = /** @type {{ state: () => any, pending?: () => string | null } | null} */ (null),
  onFound = /** @type {(release: any) => void} */ (() => {}),
  log = /** @type {(message: string) => void} */ (() => {}),
  now = Date.now,
  setTimer = setTimeout,
  clearTimer = clearTimeout,
}) {
  let timer = null;
  let running = false;
  let inFlight = null;
  let failed = 0; // automatic checks in a row

  function saved() {
    const u = readSettings().updates;
    return u && typeof u === "object" ? u : {};
  }
  const save = (patch) => writeSettings({ updates: { ...saved(), ...patch } });
  const weekly = () => saved().weekly === true;
  const testBuilds = () => saved().testBuilds === true;

  function state() {
    const { checkedAt, latest, latestTest, skipped } = saved();
    // Gone by itself once that version is installed. A test build only
    // while the switch is on, and only when it is newer than the release.
    let available = latest && isNewer(latest.version, currentVersion) ? latest : null;
    if (testBuilds() && latestTest && isNewer(latestTest.version, currentVersion) && (!available || isNewer(latestTest.version, available.version)))
      available = latestTest;
    // A skipped test build doesn't hide the release that came out as well.
    if (available && available === latestTest && available.version === skipped && latest && isNewer(latest.version, currentVersion)) available = latest;
    return {
      currentVersion,
      isTestBuild: isTestVersion(currentVersion),
      weekly: weekly(),
      testBuilds: testBuilds(),
      checkedAt: typeof checkedAt === "number" ? checkedAt : null,
      available: available && { ...available, skipped: available.version === skipped },
      packageManager,
      install: installer ? installer.state() : null,
    };
  }

  const getJson = (url) => getGithubJson(fetch, url, "application/vnd.github+json", { log, label: "update check" });

  async function request() {
    const latest = parseRelease(await getJson(LATEST_URL));
    const newRelease = !!latest && isNewer(latest.version, currentVersion);
    // The list only for test builds, while the switch is on, or for the notes
    // of the releases in between: without it the newest one's have to do.
    const list = testBuilds() ? await getJson(LIST_URL) : newRelease ? await getJson(LIST_URL).catch(() => null) : null;
    const latestTest = (testBuilds() && parseTestBuilds(list)[0]) || null;
    for (const found of [latest, latestTest])
      if (found && isNewer(found.version, currentVersion)) found.notes = notesSince(list, found.version, currentVersion) || found.notes;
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

  // Once a week; once a day with test builds on, which come out nightly.
  function due() {
    const { checkedAt } = saved();
    // A time in the future means the clock was wrong then.
    return typeof checkedAt !== "number" || checkedAt > now() || now() - checkedAt >= (testBuilds() ? DAILY_MS : WEEK_MS);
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
        failed = 0;
        // The daily check says each version once; the weekly one repeats itself.
        const again = testBuilds() && !!available && saved().notified === available.version;
        // Installed already, or it will be when Kotoba closes ("Later").
        const waiting = !!available && !!installer && !!installer.pending && installer.pending() === available.version;
        if (available && running && !again && !waiting && !available.skipped) {
          save({ notified: available.version });
          onFound(available);
        }
      } catch {
        // No connection: quietly try again.
        schedule(Math.min(RETRY_MS * 2 ** failed++, RETRY_MAX_MS));
        return;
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
    // "Skip this version": no notice and no mark until a newer one is found.
    // null takes it back.
    skip(version) {
      save({ skipped: parseAnyVersion(version) ? version : null });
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
  parseTestBuilds,
  installedBy,
  LATEST_URL,
  LIST_URL,
  notesSince,
  DAY_MS,
  WEEK_MS,
};
