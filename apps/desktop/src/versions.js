// Settings > Updates > "All versions" (#320): install any release from 1.0
// on, going back included. Only on a click, like everything in ADR 0047.
//
// - The list: GitHub's releases for this repository, only published plain
//   vX.Y.Z tags from 1.0 on that carry a release.json (0.x releases have
//   none), newest first, each with the library format (`schema`) its
//   release.json gives.
// - The library's format comes from the api (/api/health `library.schema`).
//   A release with the same format installs normally; a newer format is fine
//   too (it migrates upward). An older format, or none given, can only be
//   forced: the caller must pass the version number typed by the user.
// - Every install from here makes a library backup first (src/backup.js
//   autoBackup), then downloads and checks the version (src/updateinstall.js).
// - A forced downgrade sets `allowNewerLibrary` in settings.json, so the
//   older app starts its api with KOTOBA_ALLOW_NEWER_SCHEMA=1 (#317,
//   src/startfailure.js). It is cleared once a version that knows the
//   library's format runs again (`shouldClearForced`).
//
// No electron import; everything is injected.
"use strict";

const { parseVersion, isNewer, plainNotes } = require("./updates");
const { parseManifest, downloadBase } = require("./updateinstall");

const REPO = "Hylkw213/Kotoba";
const RELEASES_URL = `https://api.github.com/repos/${REPO}/releases?per_page=100`;
const TIMEOUT_MS = 15 * 1000;
// At most this many releases are looked at (each needs its release.json).
const MAX_RELEASES = 40;

const OFFLINE = "Couldn't reach GitHub. Check your internet connection and try again.";
const BUSY = "GitHub isn't answering properly right now. Try again later.";

// The releases GitHub lists that can be installed from here, newest first:
// { version, url, notes }. release.json's presence is taken from the assets;
// its contents are read separately.
function parseReleaseList(json) {
  if (!Array.isArray(json)) return [];
  const out = [];
  for (const r of json) {
    if (!r || typeof r !== "object" || r.draft || r.prerelease) continue;
    const v = parseVersion(r.tag_name);
    if (!v || v[0] < 1) continue;
    if (!Array.isArray(r.assets) || !r.assets.some((a) => a && a.name === "release.json")) continue;
    out.push({
      version: r.tag_name.replace(/^v/, ""),
      url: `https://github.com/${REPO}/releases/tag/${r.tag_name}`,
      notes: plainNotes(r.body),
    });
  }
  out.sort((a, b) => (isNewer(a.version, b.version) ? -1 : isNewer(b.version, a.version) ? 1 : 0));
  return out.slice(0, MAX_RELEASES);
}

// How a release's library format fits the library: "same", "newer" (it
// migrates the library upward), "older" (it can't read what the library has
// become), or "unknown" (no format given, or the library's isn't known),
// which is treated like "older".
function schemaFit(releaseSchema, librarySchema) {
  if (!Number.isSafeInteger(releaseSchema) || !Number.isSafeInteger(librarySchema)) return "unknown";
  if (releaseSchema === librarySchema) return "same";
  return releaseSchema > librarySchema ? "newer" : "older";
}

const needsForce = (fit) => fit === "older" || fit === "unknown";

// At startup, once the api answered: the forced-downgrade flag goes once a
// version that knows the library's format runs again.
function shouldClearForced(settings, health) {
  if (!settings || settings.allowNewerLibrary !== true) return false;
  const lib = health && health.library;
  if (!lib || !Number.isSafeInteger(lib.schema) || !Number.isSafeInteger(lib.known)) return false;
  return lib.schema <= lib.known;
}

/**
 * @param {object} deps
 * @param {(url: string, opts: any) => Promise<any>} deps.fetch
 * @param {string} deps.currentVersion
 * @param {() => Promise<number | null>} deps.librarySchema  from /api/health
 * @param {any} deps.installer  src/updateinstall.js
 * @param {(version: string) => Promise<string>} deps.backup  makes a backup, resolves to its path
 * @param {(patch: object) => void} deps.writeSettings
 * @param {() => number} [deps.now]
 * @param {(message: string) => void} [deps.log]
 */
function createVersions({ fetch, currentVersion, librarySchema, installer, backup, writeSettings, now = Date.now, log = () => {} }) {
  let listed = new Map(); // version -> entry, from the last list()

  async function getJson(url, accept) {
    let res;
    try {
      res = await fetch(url, {
        headers: { Accept: accept, "User-Agent": "Kotoba", "Accept-Language": "en" },
        credentials: "omit",
        cache: "no-store",
        signal: AbortSignal.timeout(TIMEOUT_MS),
      });
    } catch (err) {
      log(`versions: ${err && err.message}`);
      throw new Error(OFFLINE);
    }
    const json = res.ok ? await res.json().catch(() => null) : null;
    if (!json) {
      log(`versions: unusable answer (HTTP ${res.status}) from ${url}`);
      throw new Error(BUSY);
    }
    return json;
  }

  // The button. -> { versions: [...], librarySchema }
  async function list() {
    const [releases, lib] = await Promise.all([
      getJson(RELEASES_URL, "application/vnd.github+json").then(parseReleaseList),
      librarySchema().catch(() => null),
    ]);
    const entries = await Promise.all(
      releases.map(async (r) => {
        const manifest = await getJson(`${downloadBase(r.version)}/release.json`, "application/json")
          .then((j) => parseManifest(j, r.version))
          .catch(() => null);
        const schema = manifest ? manifest.schema : null;
        const fit = schemaFit(schema, lib);
        return { ...r, schema, fit, needsForce: needsForce(fit), installed: r.version === currentVersion };
      }),
    );
    listed = new Map(entries.map((e) => [e.version, e]));
    return { versions: entries, librarySchema: lib };
  }

  // Install `version`: a newer one than this always; any other only from
  // the list, and one with an older library format only with `confirm`
  // equal to the version (typed by the user). Backup first.
  async function install(version, { confirm = null } = {}) {
    if (typeof version !== "string") throw new Error("bad version");
    if (["backup", "downloading"].includes(installer.state().phase)) return installer.state();
    const entry = listed.get(version);
    const newer = isNewer(version, currentVersion) && (!entry || !entry.needsForce);
    if (!newer && !entry) throw new Error("Show all versions first.");
    const forced = !newer && entry.needsForce;
    if (forced && confirm !== version) throw new Error(`Type ${version} to confirm installing this older version.`);

    installer.report({ phase: "backup", version, error: null, code: null, received: 0, total: 0 });
    let backupFile;
    try {
      backupFile = await backup(version);
    } catch (err) {
      log(`backup before installing ${version} failed: ${err && err.message}`);
      installer.report({ phase: "error", error: `The backup before installing failed, so nothing was installed: ${err && err.message}`, code: "backup" });
      return installer.state();
    }
    const st = await installer.install(version);
    if (st.phase === "ready") {
      // Remembered across the restart; cleared when a version that knows the
      // library's format runs again (shouldClearForced).
      writeSettings(
        forced
          ? { allowNewerLibrary: true, forcedDowngrade: { version, backup: backupFile, at: now() } }
          : { allowNewerLibrary: undefined, forcedDowngrade: undefined },
      );
    }
    return { ...st, backup: backupFile };
  }

  return { list, install };
}

module.exports = { createVersions, parseReleaseList, schemaFit, needsForce, shouldClearForced, RELEASES_URL };
