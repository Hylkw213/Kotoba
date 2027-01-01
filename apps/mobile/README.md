# Kotoba companion (Android)

The phone app for [Kotoba](../../README.md). It pairs with the Kotoba
desktop app once, by QR code, and afterwards reconnects on its own over your
Wi-Fi. With it you can:

- browse your library, start an M4B/MP3 export of a book or of some of its
  chapters and download it to the phone;
- send books from the phone into the library: PDF, EPUB, MOBI, Word, text and
  Markdown files ("Open with", share sheet or file picker);
- listen offline: chapters, skip, speed, sleep timer, bookmarks,
  read-along, lock-screen and Bluetooth controls, and the Library as last
  seen, with your position and settings synced back to the desktop;
- listen to any book without the computer: Android's own voice reads it when
  there is no prepared audio ([Phone voice](../../docs/user-guide.md#phone-voice)). An EPUB
  opened while the computer is out of reach, or with no computer paired at
  all, can be read right away.

Android 10 or newer.

It comes as an APK with each Kotoba release after 1.1, and updates itself from
there when you ask it to. It is not in the Play Store.

## Install

1. On the phone, open the project's GitHub **Releases** page and download
   `Kotoba-<version>.apk` from the latest release (the same release as the
   desktop packages; use the same version on both).
2. Open the downloaded file. Android asks you to allow your browser (or file
   manager) to install unknown apps the first time; allow it, then install.

**To update:** **Settings > About > Check for updates**, then **Install Kotoba
x.y.z**. Kotoba downloads the APK from GitHub and opens Android's installer; the
first time, Android asks whether Kotoba may install apps. Your downloads,
bookmarks and pairing are kept. Turn on **Check once a week** there to get a dot
on Settings when there is a new version. **Show test builds** there also offers
the nightly test builds; going back to an older release from one takes an
uninstall, which deletes the app's downloads. Installing a newer APK by hand over
the old one does the same.

Every release APK is signed with the same Kotoba key, which is what lets an
update install over the previous version. An APK from anywhere else (or one
you built yourself without the key) won't install over it: uninstall first,
which deletes the app's downloads.

## Pair with the desktop

Not needed to read EPUBs with Android's own voice: choose **Add a book** on the
first screen, and pair later if you want.

1. Open Kotoba on your computer.
2. Go to the **Phone** panel and choose **Pair a new phone**.
3. In the phone app, tap **Scan code** and scan the QR code.

The phone and the computer need to be on the same network. The computer
connects to the phone (the phone listens on TCP 47800-47803 while the app is
open or a transfer runs), so the computer needs no open ports or firewall
rule. All traffic is HTTPS pinned to the desktop's certificate, whose
fingerprint is in the QR code. The desktop's Phone panel lists paired phones
and can revoke them. Background and protocol: the
[user guide](../../docs/user-guide.md#phone-companion),
[phone-companion-plan.md](../../docs/phone-companion-plan.md) and
[ADR 32](../../docs/architecture/decisions/0032-phone-companion-lan-listener.md).

## Development

Flutter stable (Dart ^3.12, see `pubspec.yaml`). From the repo root:

| Command | What it does |
|---|---|
| `just mobile-test` | `flutter test` (`flutter analyze` runs in CI too) |
| `just mobile-linux` | Runs the app as a Linux desktop Flutter app, already paired with the Kotoba running on this machine (start it first with `just dev-app`). The quickest dev loop; no phone or emulator needed |
| Worktree hub, **Phone** (the maintainer's own tool, not in this repo) | This worktree's app on an Android emulator in the browser (`http://<name>.localhost:7000/__hub/phone`): built and installed as its own app, paired with the worktree's desktop app on the hub, hot reload on save, the phone's sound in the tab. No phone needed, and the phone voice works |
| `just mobile-offline-e2e` | The offline player end to end: `integration_test/offline_test.dart` on the Linux build, paired with a computer that is never in reach, two books saved (one with a gap). Uses a throwaway data folder; needs ffmpeg |
| `just mobile-apk` | Release APK at `build/app/outputs/flutter-apk/app-release.apk` (see Signing) |

Two tests need Android, with an offline English voice installed (an emulator
image with Google APIs has one):

- `flutter test integration_test/phone_voice_engine_test.dart -d <device>`:
  the real text-to-speech engine, and how fast it is.
- `flutter test integration_test/phone_voice_offline_test.dart -d <emulator>
  --dart-define=KOTOBA_THROWAWAY=1`: a book with only its text, read in the
  whole app. It replaces the app's pairing and library, so use an emulator.
  Add `--dart-define=KOTOBA_MINUTES=30` to let it read on that long.

`flutter run` on a USB-connected phone works as usual. The UI's design
rules are in [DESIGN.md](DESIGN.md).

## Signing

Release builds are signed with the key read by
`android/app/build.gradle.kts`, from either

- env vars `KOTOBA_KEYSTORE` (path), `KOTOBA_KEYSTORE_PASSWORD`,
  `KOTOBA_KEY_ALIAS`, `KOTOBA_KEY_PASSWORD`, or
- `android/key.properties` (gitignored): `storeFile`, `storePassword`,
  `keyAlias`, `keyPassword`.

Without either, a release build falls back to the debug key and Gradle warns.
Such an APK is fine for your own phone but must never be handed out: users
who install it can't update to a properly signed one without uninstalling.
`KOTOBA_REQUIRE_RELEASE_KEY=1` turns the fallback into an error.

CI (`.github/workflows/package.yml`) uses neither: its `android` job builds the
APK without any secret, and `android-sign` puts the release key's signature on
it without running any code of ours
([ADR 60](../../docs/architecture/decisions/0060-test-builds-have-the-phone-app.md)).
In a repo without the three secrets below that job only warns, and releases and
test builds go out without an APK.

**Creating the key (once, by the maintainer):** `scripts/mobile-keystore.sh`
generates `~/.local/share/kotoba-signing/kotoba-release.jks`, writes
`android/key.properties`, and prints the `gh secret set` commands for CI's
three secrets (`KOTOBA_KEYSTORE_BASE64`, `KOTOBA_KEYSTORE_PASSWORD`,
`KOTOBA_KEY_ALIAS`). They go into the repository's `release` environment
(`gh secret set ... --env release`), not into repository secrets: the
environment only lets runs on `main` or a `v*` tag use them, so a workflow
edited on another branch can't read the key. Back up the keystore and its password off this
machine: if it's lost, no existing install can ever be updated again.

## Releases and versions

The phone app has the same version as the desktop app: `version:` in
`pubspec.yaml` and `appVersion` in `lib/app_info.dart` (a test keeps those
two equal) match `apps/desktop/package.json`. The build number after the `+`
is Android's version code, which has to grow with every build that is installed
over another: `(x*10000 + y*100 + z) * 10000 + n`, where `n` is 9999 for a
release and the run number for a test build (1.1.0 is 101009999, 1.2.0-dev.13
is 102000013). `scripts/release-manifest.py --version-code <version>` prints it.

For a `v*` tag, `.github/workflows/package.yml` builds the signed APK and
attaches it as `Kotoba-<version>.apk` to the GitHub Release alongside the
desktop packages. The app's own update looks for exactly that name
([ADR 59](../../docs/architecture/decisions/0059-the-phone-app-updates-itself.md)).
The test builds of `dev` have one too: every night, and when `just test-build`
starts one. A test build started on `dev` itself has none, because only runs on
`main` and `v*` tags can use the key.
The tag must match both versions, or the run fails before publishing
anything. The run's "Show signer" step prints the signing certificate's
SHA-256, which should always be the same.
