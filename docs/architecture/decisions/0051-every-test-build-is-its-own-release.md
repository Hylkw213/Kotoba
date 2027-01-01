# 51. Every test build is its own release

Date: 2026-12-26

## Status

Accepted. ADR 60 adds the phone app. Replaces how ADR 47 publishes and finds test builds (#318, #321).

## Context

Test builds came from one rolling pre-release, `latest-build`, whose files
were replaced at every build. That release no longer exists, only its tag, so
**Show test builds** never found anything. It can't come back either: the
repository has immutable releases on, so a new `latest-build` could be
published once and never refreshed. Turning that setting off for the sake of
test builds would weaken the version releases too.

It was also only rebuilt by hand, from `main`, while changes now collect on
`dev` and reach `main` in one go at a release: by then a test build shows
nothing new. And its notes were the same sentence every time.

## Decision

- **One pre-release per build**, tagged `test-X.Y.Z-dev.N`, with everything
  uploaded to a draft and published in one step
  (`scripts/publish-test-build.sh`). What the app has found can't change
  between the check and the download. Not `v…`: a ruleset forbids deleting
  `v*` tags.
- **The newest ten are kept**, older ones are deleted with their tag.
- **Built from `dev`, every night it changed**, by the scheduled run of
  `.github/workflows/package.yml`; `just test-build` makes one at once.
- **Notes that say what is new**: the commits since the last test build, then
  the changelog entries waiting for the next release, then the commit.
- **The app reads GitHub's list of releases** and takes the newest
  `test-X.Y.Z-dev.N` that has a `release.json`. As before, that request is
  only made while **Show test builds** is on. Turning it on checks at once.
- **The notes cover every version since the user's own**, not only the newest:
  the "since the last test build" parts of the builds in between, or the
  releases in between. For a release that takes the list too, one more
  anonymous request, made only when a check has found a new release.
- **Skip this version** keeps a version from being announced or marked until a
  newer one is found. Settings > Updates still offers it.
- **Updates clean up after themselves.** At startup the installer or the
  half-finished AppImage an earlier update left is deleted. After an install
  that worked, only the five newest automatic library backups stay, plus the
  newest one made on a release (the way back after many nightly builds) and
  every one made before a forced downgrade. The backup of an install that failed
  or was cancelled is removed again. Files with any other name are
  never touched.
- **An AppImage restarts through the system's shell**
  (`apps/desktop/src/relaunch.js`), not `app.relaunch()`: Electron's helper
  runs from the AppImage's mount and dies with it.
- **With test builds on, the automatic check is daily** instead of weekly (it
  is still off by default), and tells about each version once.
- **All versions lists the test builds too** while the switch is on, so a bad
  one can be traded for the one before it, under the same library format
  rules as any version.
- **A version that was found stays marked** on Settings and its General
  category until it is installed; the notice alone goes away in 30 seconds.

## Consequences

- The nightly run only starts once this workflow is on `main`: GitHub runs
  schedules from the default branch.
- Kotoba 1.0.0 still looks for `latest-build` and finds no test builds.
  People get there by installing 1.1 or a test build by hand.
- `dev` is checked by `scripts/dev-land.sh` on the maintainer's computer, not
  by CI, before a nightly build publishes it.
- There is no fixed download link for the newest build any more.
- Kotoba 1.0.0 doesn't start on a library a 1.1 test build has opened (a
  column it reads is gone), also when forced. The library stays intact and
  opens again in the newer version.
- On Windows, a power cut in the seconds the installer replaces the files
  leaves no app; the library stays, and running the setup again repairs it.
