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
5. Start an **internal test** (next section). This is as far as we go for now:
   no closed test, no open test, nothing public.

## Internal test

A small private test: only the people on the list can install the app, and it
can't be found in the store.

1. In the Play Console, go to Testing > Internal testing. On the Testers tab,
   make an email list with the Google accounts of the testers (at most 100;
   your own is enough to begin with) and save it.
2. Create a release, upload the signed `.aab`, add a line of release notes and
   roll it out to internal testing.
3. Copy the opt-in link from the Testers tab and send it to the testers. Each
   opens it with the Google account on the list, accepts, and installs Kotoba
   from the Play Store. The first time it can take a while to show up.
4. On a real phone, try at least: add a book and listen with the screen off,
   scan the pairing code of the desktop app, and download a book's audio.

The store texts, screenshots and forms below don't have to be finished for
this. If the Console does ask for one of them at upload, the answers are below.

Every upload needs a higher version code. It comes from the version
(`x*10000 + y*100 + z`), so two uploads of one version are refused.

## Later, not now

Going public needs the finished store page and forms, and on a new personal
account a **closed test** first: 12 testers who stay in it for 14 days in a
row. The internal test doesn't count towards that.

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
