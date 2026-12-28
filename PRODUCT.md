# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

(The desktop app is Electron loading the `apps/web` React SPA via the
`kotoba://app` scheme; its design language is web, not native.)

## Users

Primary: the author, using Kotoba daily on a Linux laptop as a personal
read-aloud reader for EPUB and PDF books. Secondary: privacy-minded Linux users who install it
from the AUR / AppImage / .deb and want the same thing: their own
PDF/EPUB books read aloud locally, with no cloud service.

## Product Purpose

Turn the user's own PDF and EPUB books into listenable audio, entirely on
their own machine. Kotoba extracts clean text, splits it into segments,
synthesizes them with a local TTS engine (Kokoro by default), and plays
them back while highlighting the spoken text. Audio streams as soon as
the first segments are ready. Whole books can be exported as M4B/MP3 or
synced to a phone. It is also a reader for learning a language: a book
in the language being learned, read aloud, with its translation beside it
and its words a click away (ADR 0053). Success means a book goes from a file to listening
with no friction, and the app stays out of the way while it plays.

## Positioning

Local Speechify: the read-aloud experience of a cloud TTS reader, but
nothing leaves the machine. There are no accounts and no cloud calls at
inference time. It works offline after the first run, the window opens
no network ports, and closing it stops everything.

## Operating Context

Usage, from most to least common:

- **Listening in the background.** The user starts a book and the window
  goes behind other work. The playing state must read at a glance when
  they return to it.
- **Reading along.** The user follows the word highlighting, now and
  then.
- **Learning a language.** The user reads and listens to a book in a
  language they are learning, sentence by sentence: looks at the
  translation, looks up a word, saves it, hears the sentence again.
- **Commuting.** Every so often the user sends many books to the phone
  companion (Flutter, Android, QR pairing) to listen on the commute.
- **Choosing the next book.** The user browses a library folder of
  dozens of real books with real covers (scanned on disk, no catalog).
  Covers vary wildly in style, and some books have no cover at all.

## Capabilities and Constraints

- Tabs/areas today: Words (saved words, once there is a book to learn
  with), Documents (uploads), Library (folder of PDF/EPUB, rescan),
  Downloads/exports; reader with synced highlighting; player bar (seek,
  volume, speed); generation queue/panel; engine & voice picker;
  settings (video memory, preparing books, library folder, EPUB options); phone pairing panel;
  trash (soft delete).
- Stack: React 19 + Vite + TypeScript, zustand, plain CSS
  (`apps/web/src/*.css`); no component library.
- Runs inside Electron; CPU or AMD-ROCm GPU, so synthesis can be slow and
  progress/buffering states are common and long-lived.
- The phone companion (`apps/mobile`) follows the desktop's look in native
  Material 3; it has its own `PRODUCT.md` and `DESIGN.md`.
- License: AGPL-3.0-or-later.

## Brand Commitments

- Name: **Kotoba** (supersedes the old "Local Speechify" header).
- Must support both light and dark, following the system theme unless the
  user picks one (Settings > Appearance, desktop app). No coloured themes.
- Desired feel (user-stated): a quiet reading room. Calm and bookish. The
  book covers are the hero and the interface recedes.
- The current dark/orange look is explicitly being replaced (full
  redesign); treat it as an anti-reference, not as something to preserve.
- **Standing preference (2026-11-20, after 3 direction rounds):** the user
  wants the familiar category standard, done at full craft, not a themed
  world. The products to sit alongside are Apple Music/Books, Spotify
  desktop and Audible. Themed concepts (bunko/obi, Pelican bands, signage,
  radio dial, book-tinted chrome) were all rejected. Character comes from
  craft, not from a theme.
- Accent is colourless (white/soft white on dark), and the orange is gone.
  The book covers are the only saturated colour.

## Evidence on Hand

- The user's real library and its covers (rendered via `CoverThumb`).
- Public-domain sample PDFs in `samples/`.
- No logo, testimonials, or marketing assets exist; do not invent any.

## Product Principles

1. **Listening first.** The app's main job is the playing state. The
   learning tools stay out of the way of someone who only listens: nothing
   of them shows, beyond one item in a book's menu and a button in a book in a
   language they don't read, until a book is added to learn with. What's
   playing, how far along it is, and play/pause must be obvious from
   across the room.
2. **The books are the content.** Covers and text carry the visual
   weight, and the interface chrome stays quiet.
3. **Honest about slow work.** Generation runs locally and can take a
   long time, so show progress truthfully and calmly.
4. **Local and trustworthy.** Never imply a cloud, an account, or a
   network dependency that doesn't exist.
