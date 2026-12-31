# 39. An update check that only runs when asked

Date: 2026-12-19

## Status

Accepted. Adds one exception to "no network use after setup" (ADR 28);
keeps ADR 30's rule that the window itself can't reach the network.
Amended by ADR 51 (a second request, for the notes, once a new release was
found) and by ADR 47: on the AppImage and on Windows the user can now install
the new version from inside the app, still only on a click. ADR 59 does the
same for the phone app.

## Context

People using the AppImage, the `.deb` or the Windows installer never hear
about a new release, so bug fixes don't reach them (#94). But Kotoba
promises to stay offline once it is set up, and an app that contacts a
server by itself tells that server who uses it and when.

## Decision

- **Nothing without consent.** Settings > Updates has a **Check for
  updates** button, and a **Check once a week** switch that is off by
  default. With the switch off no timer exists and no request is made
  (tested in `apps/desktop/test/updates.test.js`).
- **The main process asks, not the window** (`apps/desktop/src/updates.js`):
  one GET to GitHub's `releases/latest` for this repository, which leaves
  out drafts and pre-releases such as the test builds. Tags that aren't a
  plain `vX.Y.Z` are ignored too. No cookies, and the User-Agent is only
  "Kotoba", without the version. The settings page says GitHub is contacted
  and that it sees the IP address.
- **It only informs.** A new version shows its release notes as plain text
  and a link to its release page, which opens in the browser. A weekly check
  that finds one shows a notice in the app. One without a connection stays
  quiet and is tried again some hours later.
- **The AUR package says to use the package manager.** Its PKGBUILD writes
  `resources/package-type` with `aur` in it. The `.deb` and `.pacman` files
  come from the release page, not from a repository, so they get the link.
- The switch, the time of the last check and the version it found are kept
  in the desktop app's own `settings.json`, not in the library's database.

- **The phone app follows the same rules** (#102,
  `apps/mobile/lib/state/update_checker.dart`): the same request, switch and
  wording under Settings > Updates, checking only while the app is on screen.
  It is the one thing the phone asks of any server but the paired computer. A
  new version shows a link to its release page, where the APK is.

## Consequences

- Most people will never turn the switch on, so many still won't hear about
  releases. That is the price of the promise.
- Kotoba depends on GitHub's API for this. If the repository moves, GitHub
  redirects the request; if the API is unavailable, the button says so.
- Installing updates automatically would need signed packages and a decision
  of its own.
