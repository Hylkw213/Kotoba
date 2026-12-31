# Contributing to Kotoba

Thanks for considering a contribution. This file covers the basics; see
[docs/development.md](docs/development.md) for deeper detail and
[CLAUDE.md](CLAUDE.md) for the day-to-day repo conventions.

## License

Kotoba is licensed under the
[GNU Affero General Public License v3.0 or later](LICENSE)
(`AGPL-3.0-or-later`). By submitting a contribution (a pull request, a patch,
or any other code or documentation), you agree that it is licensed under
`AGPL-3.0-or-later`.

## Setup

You need:

- **Python 3.12** and [`uv`](https://docs.astral.sh/uv/). Use `uv` for
  everything (`uv run --python 3.12 ...`); do not create ad hoc venvs with
  `python -m venv` or pip.
- **Node.js and npm** for `apps/web` and `apps/desktop`.
- [`just`](https://github.com/casey/just) as the task runner (`just --list`).
- **Flutter** for the Android phone companion in `apps/mobile` (only if you
  touch it).
- **Host programs**: ffmpeg, espeak-ng, and tesseract with its English data.
  Install them from your distro, for example on Debian/Ubuntu
  `sudo apt install ffmpeg espeak-ng tesseract-ocr tesseract-ocr-eng`.
  api tests that need ffmpeg are skipped, not failed, when it is missing, so a
  green run with many skips is not a full run.
- Docker (with compose) only if you want the compose dev stack (`just up`,
  `just dev`) or the architecture docs (`just diagrams`).

There is no GPU requirement. Without one, engines run on the CPU, which is
slow but correct.

To run the desktop app from a checkout with live reload, use `just dev-app`
(see `apps/desktop/README.md`).

## Running tests in short segments

The full `just test` takes under a minute on a laptop. While iterating, run only what you
touched:

```sh
# one api test file, or one test
cd apps/api && uv run pytest tests/test_export.py
cd apps/api && uv run pytest tests/test_export.py -k name

# text extraction package
cd packages/textpipe && uv run --python 3.12 pytest

# web UI
cd apps/web && npx vitest run src/components/Foo.test.tsx
cd apps/web && npm run build        # type-checks (tsc --noEmit) and builds

# desktop app (node --test, nothing is spawned)
cd apps/desktop && npm test

# phone companion
just mobile-test
```

Anything that synthesizes speech should use a sentence or two of text, not a
whole book. `just test` runs textpipe, api and web suites together; run it
once before opening a larger PR if you can. `just e2e` runs the browser suite
in `tests/e2e`, on an api with a fake voice that it starts itself.

## Rules that are easy to miss

- **Engine schema mirror.** `engines/common/schemas.py` is the source of
  truth for the engine HTTP wire schema, and `apps/api/app/engine_schemas.py`
  is a verbatim mirror. If you change either, change both identically in the
  same PR, then run `just contract` against a running engine (it defaults to
  Kokoro on `:8101`).
- **Desktop runtime lock files.** When the dependencies of `packages/textpipe`,
  `apps/api`, or Kokoro (`engines/kokoro/Dockerfile`) change, run
  `scripts/lock-desktop-runtime.sh` and commit the result in
  `apps/desktop/runtime/`. `scripts/lock-desktop-runtime.sh --check` fails if
  they are stale (it needs network).
- **CHANGELOG.md is kept by hand, through `changelog.d/`.** For any
  user-visible change, add a file `changelog.d/<issue>-<a few words>.md` with
  the entry as it should read in `CHANGELOG.md` (see `changelog.d/README.md`).
  Don't edit `CHANGELOG.md` itself: every PR adding to the top of the same
  section conflicted with every other one. A release moves the files in.
- **UI is built from shared parts.** Before changing anything on screen,
  read [docs/ui-atomic-design.md](docs/ui-atomic-design.md) (ADR 48): use the
  parts in `apps/web/src/ui/` (phone: `apps/mobile/lib/ui/`), never copy
  their markup or CSS into a feature, and make anything you find twice into
  one part. `apps/web/src/ui/atomic.guard.test.ts` enforces it.
- **ADRs.** Architectural changes get a numbered decision record in
  `docs/architecture/decisions/`, following the existing format (Status,
  Context, Decision, Consequences). Read ADRs 29, 30 and 32 before touching
  anything that listens on a socket or port; the security model is described in
  [SECURITY.md](SECURITY.md).

## Branches and pull requests

1. Open an issue first for anything larger than a small fix, so we can agree on
   the approach.
2. Branch from `main`, keep the branch focused on one change.
3. Open a pull request against `main` and fill in the template. Say which test
   segments you ran.
4. Expect best-effort review: this is a solo-maintained project.

`main` is protected, for the maintainer too: nothing lands without a pull
request, every CI job must pass on a branch that is up to date with `main`,
review conversations must be resolved, history stays linear (squash or
rebase merge), and the maintainer approves every pull request before it is
merged (a new push after an approval needs approving again). Force pushes and deleting `main` or a `v*` release tag are
blocked.

CI on a pull request only runs the jobs for the parts of the repo it
touches (a phone-only change skips the Python and web suites, for example);
the paths are in `scripts/ci-changes.sh`. A change to CI itself runs
everything, and so does every push to `main`.

## Versions and releases

Versions are `MAJOR.MINOR.PATCH` ([semantic versioning](https://semver.org)),
tagged `v1.2.3`. The desktop app and the phone app always share one version.

1. **MAJOR**: a breaking change: an older Kotoba can no longer read the
   library, settings or exports, a feature is removed, or upgrading needs
   the user to do something by hand.
2. **MINOR**: a new feature, or a visible change in behavior.
3. **PATCH**: only fixes (and docs, dependency updates).

While the version is `0.x` (pre-1.0), a breaking change bumps MINOR, not
MAJOR. `1.0.0` is the maintainer's call.

Merging to `main` is not a release. Every night that `dev` changed, it is
built and published as a test build, a pre-release tagged
`test-X.Y.Z-dev.N` (`just test-build` makes one at once; ADR 51). A version is cut when there's something worth shipping:

1. Check the release notes with `scripts/release.sh --notes Unreleased`: the
   entries in `changelog.d/` plus any under `## Unreleased` in `CHANGELOG.md`.
   They become the new version's section and its GitHub release notes.
2. Run `scripts/release.sh patch|minor|major` (or an exact `X.Y.Z`) on an
   up-to-date, clean `main`. It sets the version everywhere, opens a
   "Release X.Y.Z" pull request, merges it once CI passes and tags it.
3. The tag builds every package into a **draft** GitHub release. Try the
   AppImage and the Windows installer from the draft, then publish it.

## Commit messages

History uses short, imperative-style summaries, often with an area prefix
followed by a colon, with no trailing period. Examples from the log:

```
desktop: scripts/update-app.sh, one-command update to the latest committed version
api: normalise legacy/unknown stored gpu_mode at every DB read
docs: deployment doc describes the native desktop runtime
Phone: drop the connecting/searching banner; keep only the revoked one
Skip EPUB photo credits (toggleable); sidebar-category Settings dialog
```

Prefixes such as `api:`, `web:`, `desktop:`, `engines:`, `docs:` and `release:`
are common but not required. Explain the why in the body when it is not
obvious.

## Reporting problems

Use the issue forms for bugs and feature requests. For security issues, do not
open a public issue; follow [SECURITY.md](SECURITY.md). Everyone taking part is
expected to follow the [Code of Conduct](CODE_OF_CONDUCT.md).
