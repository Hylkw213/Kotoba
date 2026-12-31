# 47. Installing a new version from GitHub, inside the app

Date: 2026-12-22

## Status

Accepted. Its test builds are published differently since ADR 51. Amends ADR 39 ("it only informs") and settles what it left open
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
  `release.json`. A connection that breaks off or stalls goes on where it was;
  a mismatch deletes the file and says so. Cancel and quitting stop the backup
  or the download.
- **AppImage**: the download goes next to the running AppImage, is made
  executable and renamed over it in one step. "Restart to update" starts the
  new file; "Later" leaves it for the next start. A folder Kotoba can't write
  to gets the release link instead. `$APPIMAGE` only counts when Kotoba runs
  from that AppImage's mount: a copy opened from another AppImage (a terminal,
  an editor) inherits the variable. An AppImage that was moved while Kotoba is
  open isn't replaced; the message says to open it from its new place.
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
- **Any version, going back included** (#320, `apps/desktop/src/versions.js`):
  Settings > Updates > All versions lists, when asked, the published
  `vX.Y.Z` releases from 1.0 on that carry a `release.json`, newest first,
  with their notes; the installed one is marked. Each release's `schema` is
  compared with the open library's (`/api/health` `library.schema`). The same
  or a newer format installs normally, and so does a newer version whose
  format couldn't be read. An older one (or, going back, none given) is greyed
  out; **Force install** shows what it may break and needs the version number
  typed, which the main process checks too. Every install from Settings makes
  a library backup first (Documents/Kotoba backups, without audio). A forced
  downgrade sets `allowNewerLibrary` in settings.json, so the older version's
  api opens the newer library (#317); it is cleared at the first start of a
  version that knows the library's format again. Versions from before #317
  have no such guard, and the warning says so.
- **Test builds** (#321): a **Show test builds** switch under a collapsed
  Advanced part of Settings > Updates, off by default and turned on only
  after a warning (less tested; may change the library format before a
  release does; going back may need a forced downgrade or a backup). While it
  is on, the check also reads the `latest-build` pre-release's `release.json`
  (version `X.Y.Z-dev.N`) and offers it, marked **Test build**, when it is
  newer than both this copy and the latest release (`1.0.0 < 1.1.0-dev.5 <
  1.1.0`). While it is off no request is made for it, and the main process
  refuses to install one. Turning it off downgrades nothing. A copy that is a
  test build says so in Settings > Updates.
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
