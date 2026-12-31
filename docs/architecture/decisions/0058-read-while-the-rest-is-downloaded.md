# 58. Read while the rest is downloaded

Date: 2026-12-31

## Status

Accepted. Builds on ADR 28, 56 and 57. Linux only; Windows keeps the setup of
ADR 37.

## Summary

After an install or an update, a small runtime opens the books within seconds.
The voice is downloaded behind the window in use, and a graphics card's runtime
after that. The app says so in a line at the top instead of a popup over it.

## Context

ADR 56 put the order as reader, voice on the CPU, voice on the graphics card.
Downloads didn't follow it: a new install, and every update with other Python
packages, covered the app with a popup until all of it was in. With a graphics
card that is 6 GB or more, for a library that was there already.

Platform advice is to do this in the background: Apple's guidelines say a first
start shouldn't wait for a large download, and that loading should leave the
rest of the app usable.

## Decision

1. **A start needs the reader's packages only.** `requirements-reader.txt` is
   the api without the voice, the models and the language tools: 44 packages, from
   the same resolution as the whole lock file, so both fit together. It is
   used when the whole runtime isn't ready (`src/startplan.js`).
2. **The voice's runtime and the text models are installed behind the window**
   (`src/latersetup.js`). The desktop then tells the api (`PUT /api/setup`,
   which a page can't send), and the api adds the whole runtime's packages to its
   path (`later_packages.py`). Nothing restarts. The folder comes from the
   environment, never from the request.
3. **A graphics card is never waited for.** The CPU does the work until the
   card's runtime is in; then Kotoba offers a restart (ADR 41's `gpusetup.js`).
   A card without access or without C++ headers is a notice. What was being made
   with a voice that needs the card waits for that restart (`KOTOBA_CARD_LATER`).
4. **Until the voice is there** it counts as "loading": play waits and starts by
   itself. Books get their sentences from simple rules instead of the model, and
   are read in again afterwards, unless they are open (`quick_sentences.py`).
5. **A popup only when no book can be opened** because the reader's own packages
   failed to install. Everything else is a notice: progress, a failed voice download
   (tried again by itself when it was the connection), a missing program.
6. **The books folder is asked on the library page** and can be left for later.

## Consequences

- An update that changes the reader's own packages still has to download those
  before the books open, so its first start can't be offline. Shipping those packages in the
  app would solve that, for a larger download of every version.
- A book read in during the download can get slightly different sentences later.
  Its audio is matched again, as after any re-extraction.
- While a book is read in again it can be opened on the computer, but the phone
  shows it as being read in: no audio is made for it until that is done.
- There are two sets of packages on disk (about 100 MB more).
- On Windows the engine starts before the api and reports its port to it, so all
  of this needs that order turned round first.
