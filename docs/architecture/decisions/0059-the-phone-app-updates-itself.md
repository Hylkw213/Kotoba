# 59. The phone app updates itself from GitHub

Date: 2026-12-31

## Status

Accepted. ADR 60 replaces "Releases only". Extends ADR 39 and does for the phone what ADR 47 did for the desktop.

## Context

The Android app goes out as an APK on GitHub Releases, not through a store
(#329). A store would keep it up to date; without one, every update meant
finding the release in the browser, downloading the right file and opening it.

## Decision

- **Each version release has one signed APK**, `Kotoba-<version>.apk`. A
  release without it (the signing key wasn't set) is no update for the phone.
- **Install in Settings > About** asks GitHub once more what is newest,
  downloads that APK to the cache, compares size and SHA-256 with what GitHub
  lists, and opens Android's own installer. Only on a tap, as before; the
  weekly check stays off by default and only puts a dot on Settings.
- **Android guards what gets installed**: it asks the user, and refuses an APK
  signed with another key than the installed app's. The checksum is only there
  to catch a broken download.
- The installer reads the file through `UpdateProvider`, which serves the
  cache's `kotoba_update` folder and nothing else, and only to who is given an address.
- **Releases only.** The version code is `x*10000 + y*100 + z`, which leaves no
  number for a nightly test build between two releases.

## Consequences

- The app has the permission `REQUEST_INSTALL_PACKAGES`. Google Play doesn't
  allow that for an app like this, so a Play build would have to leave it out.
- The first update asks the user to let Kotoba install apps.
- Losing the signing key ends updates for everyone who has the app.
