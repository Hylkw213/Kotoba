# 45. The phone reads EPUBs itself

Date: 2026-12-21

## Status

Accepted. Amended by 0049: the phone reads PDFs too, and its books are
in a Library of the phone's own.

## Summary

The phone can take the text out of an EPUB without the computer and read it
with the phone voice (ADR 0044). Such a book lives on the phone only. The
computer never hears of it unless you send it there.

## Context

A book opened on the phone waited until the computer was in reach (#101,
#106). All extraction is Python on the computer: PDFs, Word files, OCR and
clean-up need it. An EPUB is a zip of web pages, and the phone voice needs no
more than its text.

## Decision

- **EPUB only.** Other formats still wait for the computer.
- **In Dart, in its own isolate** (`lib/epub/`), with the `html` and `xml`
  packages. It makes what the player already works with (`TextChunk`,
  `BookText`), so chapters, read-along, italics, pictures and bookmarks are
  the same code as for any book.
- **The desktop's rules, rewritten**, not shared: notes, front matter and
  printed contents are skipped, note markers dropped. The sample books are
  tested against both.
- **Own sentence splitting** instead of Android's `BreakIterator`. That one
  breaks after "Mr.", and couldn't be tested without a phone.
- **A file from anywhere is not trusted.** Own zip reader that counts what it
  really unpacks, limits on every size, no scripts, no network, no paths
  outside the book, and an import that stops making progress is ended. DRM is
  recognised and refused.
- **Its own store** (`<app data>/local_books`), apart from the copy of the
  computer's texts, which is cleaned up against the computer's library. Ids
  start with `phone-` (`LocalBooks.owns`) and everything that talks to the
  computer checks that: positions, bookmarks, listening time, now-playing,
  Connect.
- **Usable without pairing.** With nothing on the phone the first screen offers
  pairing and adding a book. With a book on it the normal app opens; there is
  no separate mode or setting to keep. Unpaired, an added EPUB goes straight
  into the Library instead of the queue, and can be sent from its menu after
  pairing. Forgetting a computer drops its library, not the phone's books.
- **Reading here doesn't replace sending.** The file stays queued, and the
  computer makes its own book of it. The two aren't linked: their sentences
  differ, so a position in one can't be trusted in the other.

## Consequences

- After the computer has processed the file, the book is in the Library twice:
  the phone's own is marked "Only on this phone" and can be removed.
- Emphasis comes from tags (`<i>`, `<em>`, `<b>`), not from a book's CSS.
- The phone keeps the EPUB beside its text, so it can be sent later.
- Changes to the desktop's extraction rules don't reach the phone by
  themselves.
