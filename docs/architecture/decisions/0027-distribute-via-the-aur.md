# 27. Distribute via the AUR as kotoba-audiobooks-bin

Date: 2026-10-16

## Status

Accepted (2026-10-18). Decided by the owner in a design interview on
2026-10-16 and accepted with the release go on 2026-10-18 (ADR 26's
publish guard passes). The owner performs the publishing steps.

## Context

The desktop app (ADR 25) builds an AppImage, a `.deb` and a `.pacman`,
meant to be attached to GitHub releases. A downloaded `.pacman` installs
with `pacman -U` but never updates itself, and Arch users expect
`yay -S <name>` and updates with the rest of the system. The owner and
the build host (`arch-server`) are on Arch.

Options for Arch:

- **Arch's official repositories**: need a Trusted User to adopt the
  package, and only take open-source licenses; PolyForm Noncommercial
  (ADR 26) isn't one. Not available. (Note: Kotoba is AGPL-3.0-or-later
  since ADR 34, which is open source, but the AUR stays the chosen route.)
- **A self-hosted pacman repository**: needs hosting, signing keys and a
  `pacman.conf` edit by every user. Too much for one app.
- **The AUR**: free, the normal place for third-party Arch software,
  any license allowed, updates through any AUR helper. Needs an AUR
  account and SSH key (the owner creates them).

The name `kotoba` is taken on the AUR by an unrelated GNOME Japanese
dictionary, which installs `/usr/bin/kotoba`.

## Decision

- **Publish `kotoba-audiobooks-bin` on the AUR**, the `-bin` suffix
  because it repackages a prebuilt release rather than building from
  source (building would mean electron-builder and npm in every user's
  `makepkg`, for a byte-identical result).
- **Everything that identifies the app to the system is
  `kotoba-audiobooks`**, so both packages can be installed together: the
  executable (`/usr/bin/kotoba-audiobooks`), the `.desktop` id
  (`kotoba-audiobooks.desktop`, package.json `desktopName`), the
  `StartupWMClass` / X11 WM_CLASS (main.js sets `app.name`) and the
  electron-builder package name. The name people see stays **Kotoba**.
  The Compose project (`kotoba-app`), the GHCR image names and the data
  directory (`~/.local/share/kotoba`) don't change.
- **The source is the release's `Kotoba-<version>-x86_64.tar.gz`** (a new
  electron-builder target), with its own bundled Electron, installed to
  `/opt/kotoba-audiobooks`. Not Arch's system `electron` package: the app
  is tested against the exact Electron in `package.json`, and playback
  depends on that Chromium's MediaSource/Opus behavior (ADR 9, 25); a
  system Electron moves on its own schedule.
- **The PKGBUILD declares `docker` and `docker-compose` as dependencies.**
  `electron-builder.yml` deliberately doesn't for the `.deb`/AppImage,
  because Docker's package name differs between distros and repos
  (`docker.io`, `docker-ce`, ...) and a wrong guess blocks installation.
  The AUR package only ever installs on Arch, where the names are
  unambiguous, so that reason doesn't apply. Plus Electron's own runtime
  libraries: the `pacman.depends` list, and every library namcap finds
  the binaries linking directly.
- **A post-install message** (`kotoba-audiobooks-bin.install`) says how
  to make Docker usable: `sudo systemctl enable --now docker`, then
  either `sudo usermod -aG docker $USER` (the simple path, listed first,
  with the plain warning that docker group membership is effectively
  root) or rootless Docker. The app's own error screens
  (`apps/desktop/src/docker.js`) use the same wording.
- **`packaging/aur/` in this repo is the source of truth**; the AUR git
  repo is a rendered copy. `scripts/release-aur.sh` (the last release
  step, on `arch-server`) fills in `pkgver`, downloads the release tar.gz
  and writes real `sha256sums` (never `SKIP`), writes `.SRCINFO`, runs
  `namcap`, test-builds the package and asks before `git push`.
  The release tag scheme is `v<version>`, matching `package.json`.
- **Testing, per release**: `namcap` on the PKGBUILD and on the built
  package, and a clean-chroot build (`extra-x86_64-build`, devtools) —
  `release-aur.sh` does all three when devtools is installed. Then by
  hand: `yay -S kotoba-audiobooks-bin` on a real system and one first
  launch (Docker images pulled, app opens). `release-aur.sh --local`
  builds the package from a local `npm run dist` without publishing
  anything, for trying packaging changes.
- **The first public version is 0.2.0.** 0.1.0 artifacts bundle AGPL
  PyMuPDF and are never published.

## Consequences

- The release order is fixed: images to GHCR, app artifacts to the
  GitHub release `v<version>`, then `release-aur.sh`. The PKGBUILD can't
  be pushed before its tar.gz exists, since the checksums come from it.
- Users of the old locally built `kotoba` package (`install-app.sh`
  before 0.2.0) end up with two entries until it's removed;
  `install-app.sh` removes it when it's ours.
- An AUR package is unofficial and user-reviewed: users see the PKGBUILD
  and are expected to read it. The package ships prebuilt binaries, which
  the AUR allows for `-bin` packages.
- Keeping the AUR package current is a manual step on every release; an
  out-of-date flag on the AUR page is the signal it was missed.
- Escape hatch: if the AUR stops being worth it, the GitHub release
  artifacts keep working on their own; deleting the AUR package (an AUR
  deletion request) affects nobody's installed app.

## Source

`packaging/aur/`, `scripts/release-aur.sh`, `apps/desktop/electron-builder.yml`,
`apps/desktop/src/docker.js`

- **2026-12-08**: the first public release is **0.1.0** after all. The
  repository was recreated with a scrubbed history before going public,
  the old 0.2.0 tag and release were dropped, and versions restart at
  0.1.0. The PyMuPDF-era 0.1.0 builds mentioned above were never
  published and are not this 0.1.0: those were built from pre-ADR-26
  source; this one is built from the AGPL tree (ADR 34) with no PyMuPDF.
