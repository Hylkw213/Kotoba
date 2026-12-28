# Product

<!-- impeccable:product-schema 1 -->

## Platform

android

(Flutter, Android only; there is no iOS app. This file covers `apps/mobile`.
The root `PRODUCT.md` covers the desktop and web app.)

## Users

The same people as the desktop app, away from the computer. Primary: the
author, who sends books to the phone and listens on the commute. Secondary:
privacy-minded readers who want their own books read aloud with no cloud
service, including people who use the phone app with no computer paired.

## Product Purpose

Kotoba's library in your pocket: listen to your own books, read along with
the spoken text, and pick up where you stopped on the other device. Kotoba's
voices are made on the computer; the phone plays that audio, downloaded or
streamed. Success means a book sent to the phone plays anywhere, with no
network, from the right place.

## Positioning

A companion to the user's own computer, not to a service. The two talk
directly over the local network, over HTTPS pinned to the computer's
certificate, with no account and no server in between.

## Operating Context

- **On the move.** Listening with the screen off or one hand free, through
  the lock screen and Bluetooth controls, often with no network.
- **At home.** The phone finds the computer on the Wi-Fi: browse the whole
  library, download books, send books to it, sync positions and settings.
- **Reading along** with the highlighted text, now and then.
- **Learning a language.** Sentence by sentence, with the translation under
  the text and its words a tap away.
- **No computer.** An EPUB or PDF is opened on the phone and read by
  Android's own voice.

## Capabilities and Constraints

- Destinations: Library, Downloads, Settings, with a mini-player and a full
  player with read-along.
- The phone does not run Kotoba's own voices. The **phone voice** (Android's
  text-to-speech) is plainer; always say which voice is reading.
- The computer is often out of reach. That is a normal state, not an error:
  what is on the phone keeps working and changes sync later.
- Pairing is one QR scan on the same network. The computer connects to the
  phone, not the other way round.
- Android 10 or newer. Use the same version on phone and computer.
- Stack: Flutter with Material 3; the rules for building UI are in
  `CLAUDE.md` here, the visual system in `DESIGN.md`.
- Terms to keep: "phone voice", "On this phone", "Only on this phone",
  "your computer".

## Brand Commitments

- Name: **Kotoba**. The same calm, bookish feel as the desktop: a quiet
  reading room, with the covers as the hero.
- Light and dark, both colourless. Covers are the only saturated colour; no
  accent and no wallpaper (Material You) colours.
- The familiar category standard at full craft, never a themed concept.

## Evidence on Hand

- The user's real library and its covers, and the sample PDFs in `samples/`
  at the repo root.
- No testimonials or usage numbers exist; do not invent any.

## Product Principles

1. **Listening first.** What is playing, where it is and play/pause are
   obvious at a glance and reachable with one thumb.
2. **Offline is normal.** Show what works now, and never a dead end because
   the computer is away.
3. **The books are the content.** Covers and text carry the weight; learning
   tools stay out of sight until a book is added to learn with.
4. **Never lose the reader's place.** Position, bookmarks and downloads
   survive updates, lost connections and voice changes.
5. **Honest and local.** Say plainly what is on the phone, what needs the
   computer and which voice is reading. Never imply a cloud or an account.

## Accessibility & Inclusion

- Large system font sizes never clip text, and the system's reduced-motion
  setting is respected.
