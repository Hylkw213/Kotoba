# 49. The phone has its own library, and reads PDFs

Date: 2026-12-23

## Status

Accepted. Amends 0045 (the phone reads PDFs as well as EPUBs). ADR 62 replaces
the computer's collections on the phone with the phone's own.

## Summary

The phone's Library is the books on the phone, the same with or without the
computer in reach. The computer's library slides down from its name at the top
of the Library, to send books to the phone; Downloads follows them. The phone
also reads the text of a PDF itself.

## Context

The Library showed the computer's library when the computer was in reach, and
only the books on the phone when it wasn't (#344). The same tab changed under
the user's hands, removing a book from it deleted it on the computer, and what
was on the phone was spread over the Library and the Downloads tab.

## Decision

- **Two lists.** Library = the computer's books on this phone
  (`PhoneLibrary`, `<app data>/phone_library.json`, each kept as the computer
  last described it, brought up to date when it lists its library) plus the
  phone's own books (`LocalBooks`). The computer's books =
  `ComputerLibrary`, with its collections, queue and search, saved for when
  it is out of reach. They are a page that slides down from the computer's
  name in the Library's bar (`showTopSheet`), not a tab: a place to get books
  from, not to be in. A first version had a Computer tab in place of
  Downloads; it was a second library to look through, and Downloads was
  missed.
- **On the phone means listed there.** Sending, preparing for the phone,
  downloading a file and playing one of the computer's books put it in the
  Library. "Remove from this phone" takes out its files, saved parts and the
  entry; the computer's copy is not touched. Deleting from the computer is
  only on the computer's page.
- **Migration once.** With no `phone_library.json` yet, what was downloaded,
  saved part by part or listened to (a saved position) is put in it.
- **Send to phone** takes the text and the audio the computer has already
  made, and nothing more: the download stops when that is in
  (`BookDownloader.prepare == false`, `onSentAll`) and the phone voice reads
  the rest. "Prepare and send" is the old "Prepare" with the download on.
- **The Library opens on Full audio**: the books with (nearly, 95%) all of
  the computer's audio on the phone. Its first filter is a drop-down
  (`DropdownChip`): Full audio, Partial audio (the phone voice reads some or
  all of it) or All books; the shelves (Not started, collections) filter
  within it. The phone voice is for when there is nothing better, so those
  books don't fill the first view, but they are not hidden either. With no
  book in full audio it opens on All books. Until the user picks one, the
  filter follows what is on the phone; a book just added on the phone shows
  All books, so it doesn't land out of sight. A search looks through every
  book. The computer's "Prepared" shelf is not in the Library: there, what
  counts is the audio on the phone.
- **The way to the computer stays.** Its name stays in the Library's bar
  while it is out of reach (a hollow dot); its page then says so.
- **Downloads stays.** What comes from the computer is followed there, as
  before; a book sent as it is shows under the books on the phone with how
  much of its audio is here. A book on its way also shows it on its card in
  the Library, and its menu there pauses, resumes, retries or stops it.
- **PDFs in Dart** (`lib/pdf/`), next to the EPUB reader of 0045 and in the
  same shape (`TextChunk`, `BookText`, one isolate, limits on every size). Own
  object reader (xref tables and streams, object streams, Flate/LZW/ASCII
  filters, a rebuilt table when it is damaged) and text of simple fonts,
  Type0 fonts with a ToUnicode map, and the standard encodings. Then a basic
  layout: lines from what is drawn, what repeats at the top and bottom of most
  pages and page numbers dropped, lines and hyphenated words joined (the
  hyphen kept by the desktop's rules), paragraphs over pages, headings by
  size, chapters from the outline, citations and links out, footnotes and
  figure labels shown but not read. No pdfium: native code and its download
  for text alone.
- **A scan goes to the computer.** Pictures of pages with next to no text
  can't be read without OCR: the phone says so and queues it for the computer.

## Consequences

- The desktop's PDF extraction is better (layout models, tables, figures,
  OCR): a PDF read on the phone is "basic", and sent to the computer it is
  read again there. The two copies are not linked (0045).
- Tested against the sample PDFs next to what the desktop makes: the novel
  word for word the same, in nearly the same paragraphs, the outline
  sample the same but for a footnote it keeps as not read, the two-column
  paper in reading order with the figures' and tables' words in.
- Word, text, Markdown and MOBI files still wait for the computer.
- The PDF reader takes files from anywhere (the file picker, "Open with"),
  so it is written to fail closed: bounded depth for objects, references and
  the page tree, a decoded-size cap per stream and per book, a token cap for
  page contents, a three-minute limit on the isolate, and a damaged page is
  left out rather than the book. Fuzzed (byte and object level) without a
  crash or a hang.
