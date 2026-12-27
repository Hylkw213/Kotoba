# Google Play

What the Play Console asks for, ready to paste. The store texts are in
[listing.md](listing.md); the icon and feature graphic here come from
`generate.sh`. Phone screenshots (at least two) still have to be made, with
books that are in the public domain.

## Order

1. Make the release key (`scripts/mobile-keystore.sh`) and back it up.
2. `just mobile-bundle` builds the signed `.aab` (CI does too, as the
   artifact `play-bundle-*`, once its `android` job is on).
3. In the Play Console, create the app: Kotoba, English, app, free.
4. Play App Signing: choose to **use your own key** and upload the release
   key, before the first release. Then the Play Store's Kotoba and the APK on
   GitHub have the same signature and can update each other.
5. Fill in the forms below, then start a **closed test**. A new personal
   account needs 12 testers who stay in it for 14 days in a row before it can
   ask for production access.

Every upload needs a higher version code. It comes from the version
(`x*10000 + y*100 + z`), so two uploads of one version are refused.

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
> an EPUB file; the phone's own text-to-speech voice reads it aloud. No
> account is needed. Pairing with a computer is optional and needs the free
> Kotoba desktop app (https://github.com/Hylkw213/Kotoba/releases) on the same
> Wi-Fi network; the video shows it.

## Data safety

Kotoba itself sends nothing to us. The QR scanner (Google ML Kit) does send
technical data to Google, and that has to be declared. Check
[Google's page](https://developers.google.com/ml-kit/android-data-disclosure)
again when filling this in.

| Question | Answer |
|---|---|
| Collects or shares user data | Yes |
| App info and performance > Diagnostics, Other app performance data | Collected, not shared; for analytics |
| Device or other IDs | Collected, not shared; for analytics |
| Encrypted in transit | Yes |
| Books, progress, bookmarks | Not declared: they only go to the user's own computer, over an encrypted connection |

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
