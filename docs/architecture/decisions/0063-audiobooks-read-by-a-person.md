# 63. Audiobooks read by a person are a voice

Date: 2027-01-01

## Status

Accepted.

## Context

People own audiobooks, or get them from LibriVox, and want to hear those instead
of a made voice, without giving up what Kotoba does with a book: the text that
lights up along, clicking a sentence to hear it, bookmarks, learning a language,
the phone. Everything in Kotoba hangs on a book being cut into parts of text
that each have their own audio and word times.

## Decision

- **A recording is one more voice of a book.** It is cut into the same parts,
  saved under the engine id `recording` with a voice id of its own
  (`rec-...`), so playback, the phone, exporting and bookmarks need not know. No
  engine makes those parts: only `services/recordings` does.
- **Found by listening.** Whisper (on the CPU, through faster-whisper, which the
  word aligner already used) writes down the words with their times; `match.py`
  lays them next to the book's. Word sequences that are in both exactly once pin
  the two together, so a passage missing on either side does no harm. What was
  misheard doesn't matter: the text shown is the ebook's. The cuts are in the
  quiet between two parts, and nothing the narrator says is cut away.
- **One is listened to at a time, but each starts soon.** First comes the opening of
  every audiobook (about six minutes), then the rest of the one that was read last.
  This is looked at after every stretch of at most ten minutes.
- **Used by itself, once.** Whoever adds an audiobook wants to hear it: the book
  switches as soon as the place the reader is at can be played. After that the
  voice is the user's choice like any other.
- **Skipped is what isn't read.** For a recording the skip settings (footnotes,
  captions, ...) don't count; the parts the narrator left out are skipped, and
  nothing else. They have 60 ms of silence, so that whatever wants a file for
  every part has one.
- **Without an ebook the text is made from the audio**, as a Markdown source that
  is read in like any other. It is written again a few times while the rest is
  listened to, and only ever grows at its end, so an open book keeps playing.
  For this a larger model is used, with half the mistakes: here they are read.
  The real ebook can take the recording over later; nothing is listened to again.
- **Another book is noticed**: when under 35% of what is said is in the text, the
  book keeps its voice and says so.
- **The original files are kept** in the book's folder, with what was heard in
  them. The parts can be cut again at any time (a book read in again, a backup
  without audio), and are never cleaned up as audio that can be made again.

## Consequences

- An audiobook takes its own size twice: the files, and the parts cut from them.
- Listening takes time: on a 4-core computer about 20 to 40 times faster than
  the audio is long, and for a book without text about 6 to 10 times. The start can
  be played after about a minute.
- In the text made from audio, names and rare words can be wrong, and chapters
  come from the files (chapter marks, or one file per chapter).
- Files locked by a shop (Audible's AAX) can't be read.
