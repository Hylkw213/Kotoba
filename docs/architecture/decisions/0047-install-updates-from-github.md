# 47. Installing a new version from GitHub, inside the app

Date: 2026-12-22

## Status

Accepted. Amends ADR 39 ("it only informs") and settles what it left open
("installing updates automatically would need signed packages and a decision
of its own"). Part 3 of the in-app updates (#319); #318 publishes the
`release.json` this relies on.

## Context

ADR 39 lets the user check for a new version, but then they have to download
it and install it by hand. On the AppImage and on Windows nothing else will do
that for them. Kotoba's packages aren't signed yet (#64), and electron-updater
would add a dependency, its own manifest format and its own update server
conventions.

## Decision

- **Only on a click.** Settings > Updates shows **Install** for a new version
  on an AppImage or a Windows (NSIS) install. The weekly check still only says
  that there is one; nothing ever downloads by itself (tested in
  `apps/desktop/test/updateinstall.test.js`).
- **Our own small installer, no electron-updater**
  (`apps/desktop/src/updateinstall.js`). The main process fetches the
  release's `release.json` from GitHub Releases over TLS (the same anonymous
  request as the check: no cookies, User-Agent "Kotoba"), picks the file for
  this kind of install, downloads it and checks its size and SHA-256 against
  `release.json`. A mismatch deletes it and says so.
- **AppImage**: the download goes next to the running AppImage, is made
  executable and renamed over it in one step. "Restart to update" starts the
  new file; "Later" leaves it for the next start. A folder Kotoba can't write
  to gets the release link instead.
- **Windows**: the installer goes to the temp folder and runs silently, per
  user, into the folder Kotoba is installed in (`/S --updated /D=<folder>`),
  once Kotoba has stopped its processes: at "Restart to update" (with
  `--force-run`, which starts the new version) or, after "Later", when the
  user quits. The upgrade's silent uninstall asks nothing and keeps
  `%LOCALAPPDATA%\Kotoba` (`build/installer.nsh`). The settings page says
  Windows may warn about the unsigned installer.
- **.deb, .pacman, tar.gz and AUR installs don't update themselves**: the
  package manager (or the user) owns those files. They keep ADR 39's link.
  `installKind()` tells them apart.
- **Trust**: GitHub's TLS and the hashes in `release.json`, which the release
  job writes into the draft before it is published (releases are immutable
  after). Signing comes later (#64) and doesn't change this flow.

## Consequences

- Whoever can publish a release on the repository can put code on users'
  computers, as they already could through the download link.
- The AppImage swap needs write access to its folder; an AppImage in a
  system folder falls back to the link.
- Releases without a `release.json` (all 0.x releases) can't be installed this
  way; their page still links the packages.
