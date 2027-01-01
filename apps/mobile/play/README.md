# Google Play

**On hold:** the app goes out as an APK on GitHub Releases only (#329). Before a
Play release, take `REQUEST_INSTALL_PACKAGES` and `UpdateProvider` out of that
build's manifest: Play only allows apps that update through Play.

What the Play Console asks for, ready to paste. The store texts are in
[listing.md](listing.md); the icon and feature graphic here come from
`generate.sh`. The phone screenshots are in `screenshots/`, in the order to
upload them.

**New screenshots:** 1080x1920, without transparency, from a release build
with only public-domain books. These were made with the Linux build (Roboto as
its font, 432x768 at scale 2.5) and books from
[Standard Ebooks](https://github.com/standardebooks), whose texts and covers
are CC0. Check that no computer's or person's name is in them.

## Order

1. Make the release key (`scripts/mobile-keystore.sh`) and back it up.
2. `just mobile-bundle` builds the signed `.aab`.
3. In the Play Console, create the app: Kotoba, English, app, free.
4. Play App Signing: choose to **use your own key** and upload the release
   key, before the first release. Then the Play Store's Kotoba and the APK on
   GitHub have the same signature and can update each other.
5. Fill in the forms below, then start a **closed test**. A new personal
   account needs 12 testers who stay in it for 14 days in a row before it can
   ask for production access.

The app meets Play's technical demands as built with Flutter 3.50.1: target
SDK 36, native libraries aligned to 16 KB, no Google services. Look again after
adding a package with native code.

Every upload needs a higher version code. It comes from the version
(`scripts/release-manifest.py --version-code`), so two uploads of one version are refused.

## App content

| Form | Answer |
|---|---|
| Privacy policy | <https://github.com/Hylkw213/Kotoba/blob/main/docs/privacy.md> |
| Ads | No |
| App access | Everything the reviewer needs works without an account. See the note below |
| Target audience | 18 and over (or 13+; not children) |
| Category | Books & Reference |
| News, health, finance, government | No |

**Note for the reviewer:**

> Kotoba works on its own: on the first screen choose "Add a book" and pick
> an EPUB or PDF file; the phone's own text-to-speech voice reads it aloud. No
> account is needed. Pairing with a computer is optional and needs the free
> Kotoba desktop app (https://github.com/Hylkw213/Kotoba/releases) on the same
> Wi-Fi network; the video shows it.

## Data safety

| Question | Answer |
|---|---|
| Collects or shares any of the required user data types | No |

Books, progress and bookmarks only go to the user's own computer, over an
encrypted connection, so they don't reach us or anyone else. The update check
is off in the Play Store's copy. Look at this again whenever a package is
added to the app: Google's ML Kit, which read the pairing code before, sent
usage data and would have made this a "Yes".

## Foreground services

Each needs a link to a short screen recording.

- **Media playback:** "Kotoba plays audiobooks and reads books aloud. The user
  starts playback with the play button and it goes on with the screen off,
  with controls in the notification. If it is interrupted, the book stops in
  the middle of a sentence." Video: open a book, press play, turn the screen
  off and on, pause from the notification.
- **Data sync:** "The user downloads a book's audio from their own computer,
  or sends a book to it, over the local network. It can take minutes and shows
  its progress in a notification. If it is interrupted, the book is
  incomplete and can't be listened to away from home." Video: tap Download on
  a book, leave the app, show the progress notification.
