# 60. Test builds have the phone app too

Date: 2026-12-31

## Status

Accepted. Extends ADR 51 and replaces "Releases only" in ADR 59 (#329).

## Context

The test builds of `dev` had only the desktop packages. The phone app changes
with the desktop app, so a test build could only be tried in full with an APK
built by hand. Two things were in the way: the version code had no number
between two releases, and the signing key is only for `main` and `v*` tags.

## Decision

- **Version code `(x*10000 + y*100 + z) * 10000 + n`**: `n` is the Package run
  number for a test build (the N in `-dev.N`) and 9999 for a release. So 1.1.1
  < 1.2.0-dev.13 < 1.2.0. `scripts/release-manifest.py --version-code` is the
  only place that works it out. No release had an APK yet, so no installed app
  is affected.
- **The same app and the same key as a release**, so a test build updates to the
  next release and tests the real update.
- **Building and signing are two jobs.** `android` runs Gradle and the packages,
  without secrets. `android-sign` has the key and runs only Android's apksigner:
  no checkout, nothing from the build. For releases too.
- **`dev` still can't use the `release` environment.** The nightly run is a run
  on `main` that checks out `dev`; `just test-build` now does the same. A test
  build started on `dev` itself (the agents' bot can) has no APK.
- **Without an APK a test build still goes out**, with a warning. A release goes
  out without one only when the key isn't set; a failed build stops it.
- **The phone offers test builds with Show test builds** (Settings > About), off
  by default. Only while it is on does the app ask for GitHub's list of
  releases, and the weekly check becomes a daily one, as on the desktop.

## Consequences

- Android refuses an older version over a newer one. Going back from a test
  build before the next release means uninstalling, which deletes the app's
  data; the app says so before it shows test builds.
- What `dev` builds gets the release signature. The split keeps the key itself
  away from that code, not a bad APK from being signed.
- There is room for run number 9998 and version 20.99.99; past that the job fails.
- A manual run on `main` no longer builds `main`'s code.
