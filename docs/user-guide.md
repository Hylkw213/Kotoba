# User guide

How to use Kotoba day to day. For installing, see the
[README](../README.md); for GPU and settings files, see
[configuration](configuration.md).

## Adding books

Choose **Add book… > Books to listen to** at the top of the library, or drop files anywhere in the
window. With a library folder (see below) the book's file is put in that folder
too, as soon as it is read in, so it holds every book. Nothing in the folder is
overwritten, and a book you have already isn't added twice. If the folder can't
be reached the book is in Kotoba at once and in the folder later. Right
after choosing the files you can put them in a collection, or in a new one; the
collection that is open is picked for you. **Add another book…** there takes
more files before you add them. You stay in the library afterwards. **Uploads** in the
sidebar shows the books that aren't in the folder, and is empty when they all
are; to put such a book there, add its file again.

**Only reading something once?** Open the file with **Open with > Kotoba** in
your file manager, or choose **Open without adding** in the Add book dialog. It
isn't put in your library: it is under **Continue**, marked "Not in your
library", with your place in it. When you haven't read it for 30 days, Kotoba
forgets it. Above the text, **Add to library** keeps it and **Forget it** removes
it from Kotoba at once. Your own file isn't touched. A file that is in your library
folder is a library book, also when you open it this way. Opening several files at once adds them all,
and **Add files you open** in Settings always adds them.

**Your place is kept while you read**, with the voice or without it: a page you
stay on moves your place there, leafing through the book doesn't. The books you
read last stay under **Continue**, however long ago that was.

**PDF, EPUB, MOBI, Word, text and Markdown**: all are dropped/uploaded the same
way; each document's Library entry shows its format as a badge and, for anything
but a PDF, "N sections" in place of "N pages" (`page_count` there counts the
files or parts the book is made of, not print pages).

For MOBI, both the old format and the newer one (KF8) are read, but not books
with copy protection (DRM), which includes most books bought from Amazon.
`.azw`, `.azw3` and `.kfx` files aren't supported.

**Word** (`.docx`): paragraphs with a heading style become the chapters, and
tables, captions, footnotes and endnotes follow the skip switches. Comments,
deleted text that is still tracked, page headers and footers and Word's own
table of contents are left out. An old `.doc` file, or one with a password, has
to be saved as a `.docx` without one first.

**Text** (`.txt`): lines that were cut off at a fixed width are joined into
paragraphs. Headings are recognized by how they look: "Chapter 1", a line of
capitals with extra space above it, or a line underlined with `===`. The legal
text of a Project Gutenberg file counts as front matter.

**Markdown** (`.md`, `.markdown`): headings become chapters and a link is read as
its text. Code blocks are shown, but not read. Pictures are left out.

From the phone you can send all of these too: with **Send a book** among
the computer's books (tap its name in the phone's Library), by sharing a file to Kotoba, or with **Open with > Kotoba** in a file
manager or browser. The phone keeps a copy and sends it when your computer is
in reach; until then it is listed at the top of the phone's Library. Word, text
and Markdown need a newer Kotoba than 0.2.0 on the computer; with an older one
they wait until you update it.

### Audiobooks read by a person

**Add book… > Audiobook** takes an audiobook you already have: one file (an M4B)
or many (an MP3 for each chapter), or drop the files on the library, together
with the ebook if you like. MP3, M4B, M4A, Opus, Ogg, FLAC and WAV work. Books
from Audible (`.aax`) are locked and don't. Free ones are on
[LibriVox](https://librivox.org), with their text on
[Standard Ebooks](https://standardebooks.org) or
[Project Gutenberg](https://www.gutenberg.org).

- **You have the ebook too:** choose it from your library or as a file. Kotoba
  listens to the recording and finds each sentence of the book in it. The book
  then changes to the narrator's voice by itself, and the text lights up along
  as with any other voice. Parts the narrator doesn't read (the copyright page,
  footnotes) are skipped, and what only the narrator says ("This is chapter
  two") is heard.
- **You only have the audio:** Kotoba writes down what it hears and makes a book
  of it, with the chapters of the files. Names and rare words can be wrong. If
  you find the ebook later, add it, and choose **I have the ebook…** in the
  voice panel: the recording moves to it.

You can start after about a minute, and go on while Kotoba listens to the rest:
about 10 to 20 minutes for a book of 4 hours with its ebook, and two or three times
that without. The first time it downloads what it needs for that (145 MB, or
490 MB for a book without an ebook). Everything happens on your computer.
With more audiobooks at once, Kotoba first listens to the start of each, and then to
the rest of the one you read last.

The recording is in the **voice panel** of the book, above the other voices: go
back to one of Kotoba's voices there whenever you like, or remove or replace the
recording. Kotoba keeps a copy of your files, so an audiobook takes about twice its
size on your disk. If the recording turns out to be of another book, Kotoba says so
and can make it a book of its own.

### Library folder

The Library tab (Settings, "Library folder path") scans a folder on your
machine for all the formats above (of files with the same name in one folder,
only the best one is taken: EPUB, then MOBI, Word, Markdown and text; a PDF is
always taken, and then Word, Markdown and text are not. Those three are also
ignored in hidden folders. Other formats and KOReader's `.sdr` sidecar folders
are ignored) and imports each as a Library document. It runs once
at api startup, when the folder is saved, and on **Rescan now** under
Settings > Library folder; there is no file watcher. Syncs are serialized and a book is imported exactly once
per `library_book_id` (a sync also removes any duplicate imports it finds).
Extraction results live in `data/docs/<id>/` and are never redone unless
you press a book's re-extract button; at most 4 books extract at a time,
the rest show as **queued**, and anything that was mid-extraction when the
api stopped is re-queued automatically on the next start.

**A long book opens before it is completely imported**: once its first
chapters are done you can read and listen, and the card says "You can start
reading". The other chapters appear by themselves; if playback gets to the end
of what there is, it waits and then goes on. Downloading, exporting and the
phone need the complete book.

**Keep the folder tidy** (Settings > Storage, off by default) names each file
after the book's title: `Steve Jobs.epub`. Turning it on first shows every old
and new name; nothing is renamed until you agree. Books you add later are then
done by themselves, and so is a book whose title you change with **Edit
details**.

- Books stay in the folder they are in.
- Other formats of the book and KOReader's `.sdr` folder are renamed along with
  it, so your reading positions are kept.
- Two books with the same title: the second becomes `Title (2).epub`.
- Not renamed: books managed by Calibre, PDFs until you set their title with
  **Edit details**, Word, text and Markdown files, and any book you rename
  yourself afterwards.
- **Put the old names back**, below the switch, undoes every rename and turns it
  off.

**A folder for each collection** (Settings > Storage, off by default) puts the
books of each of your collections in a folder with its name, in your library folder:
`History/Postwar.epub`. Turning it on first shows every move; nothing is moved
until you agree. After that the files follow when you add or remove a book,
or rename, reorder or delete a collection.

- A file can be in one folder. A book in several collections goes in the
  folder of the one highest in your list (**Manage**, on the library page). In
  Kotoba it is still in all of them.
- Books in no collection stay where they are. A book you take out of its last
  collection goes back to the folder it came from.
- A folder with the collection's name that is there already is used. A
  collection gets its folder with its first book; an empty one has none.
- Take a file out of the folder yourself, and Kotoba leaves it where you put it.
- Not moved: uploads (they have no file in the library folder) and books managed
  by Calibre. **Languages** gets no folder: it is not a collection of
  your own.
- **Put the books back**, below the switch, moves everything back to where it was
  and turns it off.

**Open folder** in Settings > Library shows the folder in your file manager.

Kotoba's database, prepared audio and voice models are never in this folder. They
are in `~/.local/share/kotoba` (Windows: `%LOCALAPPDATA%\Kotoba`). A
`metadata.db` in your library folder belongs to Calibre.

(In the Docker/source setup, the api container bind-mounts your home
directory read-write, so any path under it works with no `.env` change; see
`docker-compose.yml`.)

### Trash

Deleting a document (either tab) moves it to the **Trash** tab instead of
removing it right away: a document's own delete button, and `DELETE
/api/docs/{id}`, are both soft deletes (`documents.deleted_at`, see
`apps/api/app/services/trash.py`). Restore it from Trash any time within 7
days; after that a background purge (checked hourly) removes it for good:
the DB rows, `data/docs/<id>/`, and, for a Library book, the source file
itself off disk. A deleted Library book stays out of future syncs
(`library_ignored`) whether or not it has been purged yet, and Restore
un-ignores it too. **Delete forever** under a book in the Trash does right away
what the purge does after 7 days, its file in the library folder included.

### Author, series and Edit details

Kotoba reads each book's author and series from the file: an EPUB's author
and Calibre series (or EPUB3 collection) with the book's number in it, a
PDF's author field. Books added before this feature get the same details
filled in once at startup, without re-extracting. In the library,
**Group** puts the books under headers: by reading status, collection, author
or series. Click a header to fold its books away, or **Collapse all**; Kotoba
remembers which. **Sort** is the order inside them: recently added, or by
title. By author and title, an author's series come first in book order, then
their standalone books;
books with no author go under **Unknown author**. A book in a series shows
"Book 2 of Saga" under its title, and search matches author and series too.

If a file has the wrong or missing details, open the card's **...** menu and
choose **Edit details** to set title, author, series, book number and
language. Your edits are kept when you re-extract the book. Set the
**Language** when Kotoba detected the wrong one: it decides which voices are
suggested, how numbers are read, and how scanned pages are recognized the next
time you re-extract. If audio you already prepared would change, the dialog
says so before you save. The phone's library has the same
**Author** and **Series** options in its sort menu (editing is desktop only).

### Collections

Above the library grid is a row of filters: **In progress**, **Not started**
and **Finished** (worked out from your reading progress and "Mark as
finished"), your **Collections** in a menu, and **Prepared**. Turn on as many as
you like: In progress and Not started shows both, and a collection narrows that
to the books in it. **Clear** shows every book again. The filters work together
with search, **Sort** and **Group**.

No two collections can have the same name. To make a collection, choose **Manage collections…** in the Collections menu,
then **New collection**. A book can be in any number of collections: open its
card menu and choose **Add to collection...**, then tick the collections (or
create one there). In **Manage collections…** you drag them into order, and
rename, move or delete one from its **...** menu.
Deleting a collection never deletes the books in it. A book you move to the
Trash drops out of its collections and returns to them if you restore it.

**On the phone** collections are separate: you make them there, they work
without your computer, and nothing you do with them changes the ones on your
computer, or the other way round.

- They are chips above the phone's Library and above your computer's books
  (tap its name). **New collection** at the end of the row, or **Manage** once
  you have some, is where you make, rename and remove them. To put a book in
  one, hold it or tap ⋮ and choose **Add to collection…**.
- **Manage > Import collections from your computer** copies the computer's
  collections to the phone. One with the same name gets the books it lacks, the
  others are added; nothing on the phone is removed or renamed. Later changes on
  the computer come only when you import again. Books that aren't on the phone
  show up in the Library's collections once you send them there.
- When you send every book on your computer to the phone at once (**Select
  books**, **Select all**, **Send**), Kotoba asks whether to import the
  collections too.
- If your phone already showed your computer's collections, it keeps them as its
  own after the update.

### Re-extract

Each Library item has a re-extract button that re-runs text extraction
against the document's already-stored source file (`POST
/api/docs/{id}/reextract`). Use it after a `textpipe` improvement to
rebuild a document's chapters/blocks without delete + re-upload, which
would otherwise lose its engine/voice/speed/skip settings, reading
position, and cached audio. Settings are preserved; the reading position is
kept only if its sentence id still exists in the freshly re-extracted text
(block/sentence ids are positional, so any change in block count/order
upstream of it renumbers everything after) and is cleared otherwise; cached
audio for chunks whose text is unchanged (same `text_hash`) stays usable.
The item shows `EXTRACTING` until it finishes.

## Reading and playback

**A PDF's own pages**: for a PDF, the **Text / Pages** switch at the top of
Read & Listen shows the original pages instead of the extracted text, with
figures, tables and equations. The sentence being read is highlighted and the
page scrolls along; click a sentence to listen from there, right-click it for
a bookmark or a note. Zoom with the − / + buttons or `Ctrl` + scroll. Kotoba
remembers the choice for each book. A PDF added before this existed shows its
pages without highlighting until you choose **Re-extract text** in its menu.

**Skip toggles**: the player bar has "Skip: Captions / Footnotes / Tables /
Front matter / References" checkboxes next to the speed control. Each toggles a
per-document setting (`PATCH /api/docs/{id}/settings`) that excludes blocks
of that kind from playback. Toggling one mid-playback doesn't stop or
rebuffer audio, it just takes effect from the next chunk onward. "Front
matter" (copyright page, bylines/affiliations, dedication; the `metadata`
block kind) is **on by default** for new documents, so an EPUB doesn't start
by reading its copyright page aloud. "References" (the entries of a reference
list or bibliography) is on by default too; books added before this existed
need **Re-extract text** first. The other three default off.

**Reading settings**: the **Aa** button at the top of an open book changes how
the text looks, at once and for every book:

- **Font** (Serif, Sans, or Dyslexia, which is OpenDyslexic), **Size** (80 to
  200 %), **Line spacing** and **Width**. The sentence being read stays in view.
- **Highlight sentence** and **Highlight word** turn the two markers off
  separately, and **Strength** makes them subtler or stronger. The text keeps
  scrolling along with the voice when both are off.
- **Reset** brings back the normal look.

**Italics and bold** of an EPUB or MOBI book are shown as in the book; its own
fonts, colours and layout are not. A book added before Kotoba did this needs
**Re-extract text** first, which keeps its audio. PDFs are shown without them.
The phone shows them too; books already on it pick them up the next time it is
connected, without downloading the audio again.

**Light or dark**: Kotoba follows your system. In the desktop app, **Settings >
General** can keep it light or dark instead. In a browser there is no such
setting: there it follows the browser.

**Keyboard shortcuts** (active whenever a document is open and the focus
isn't in a text field):

| Key | Action |
|---|---|
| `Space` | Play / pause |
| `←` / `→` | Previous / next sentence |
| `J` / `L` | Skip back / forward by the skip interval (15 s / 30 s by default) |
| `Shift+←` / `Shift+→` | Previous / next chapter |
| `B` | Bookmark the sentence being played (`Shift+B` hides / shows the sidebar) |
| `S` | Say the sentence again slowly, then slower still (a book in Languages) |
| `↑` / `↓` | Speed up / down (0.1 per press, `Shift` for 0.05) |
| `?` | Toggle this shortcut list |

**Playback speed**: 0.5x to 3.5x in 0.05 steps, the same on the phone. Click
the speed button in the player bar for a slider with − / + buttons and
quick-pick chips (1.0, 1.25, 1.5, 2.0); on the phone the speed chip opens the
same controls. Speed is applied while playing and never changes the
synthesized audio or exports.

**Stop timer (desktop)**: the stopwatch button in the player bar (next to
the speed and voice buttons) stops playback for you: at the end of the
chapter you're in, or after 15, 30, 45, 60, 90 or 120 minutes. While it
runs the stopwatch lights up and a ring around it empties as the time runs
out; hover it for the exact time left, which "Cancel timer" also shows. The
last 10 seconds fade the
volume out, then playback pauses and your volume setting comes back as it
was. Using the app doesn't extend it; "Cancel timer" in the same list stops
it. The timer is not kept when you close the window.

**Sleep timer (phone)**: the phone has the same idea as a sleep timer, with
shorter presets, and touching the screen while a minute or less is left
starts a timed timer over, so you don't fall asleep to silence by accident.

**Shake to extend (phone)**: in the last two minutes of the phone's sleep
timer, shaking the phone (two firm shakes) starts it over: a timed timer goes
back to its full length, "end of chapter" moves to the end of the next
chapter. You get a vibration and a short "Sleep timer extended" message. Turn
it on in Settings > Listening > Shake to extend (off by default; this is a
phone-only setting). Earlier shakes do nothing: listening for them all the
time costs battery.
It has not yet been checked whether shaking works with the screen off.

**OS media controls**: play/pause/chapter-skip/seek back and forward (by your skip intervals) also work from
hardware media keys, a Bluetooth headset, and Linux MPRIS (`playerctl`), via
the browser's Media Session API.

**Default voice**: new documents pick up an app-level default (`Kokoro ·
Heart` at 1.0x, front matter and references skipped, out of the box) from `GET
/api/settings`, applied once at upload time. Change the defaults in Settings
(`PUT /api/settings`): the voice under **Voices**, the speed (0.5x to 3.5x)
under **Playback**, and what is left out under **Text to skip**. They apply
only to documents uploaded *after* the change, and, like everything in
Settings, are saved as you change them. A document you're already reading keeps its own settings, changeable as
always from the player bar.

**Changing voice halfway**: pick another voice of the same voice model and the
parts you've already heard keep the voice you heard them in; the rest is read in the new
one. The Voice panel then shows the book as a line of voices. Open it to give a
stretch another voice, or choose **Use ... for the whole book** to go back to one
voice; it first says how much has to be made again. A voice of another model
always reads the whole book. **Settings > Voices > Keep earlier parts when
changing voice** turns this off, from the next change on. On the phone, a book you
already downloaded keeps the audio it has until you download it again.

**Unused audio**: on the Storage page, **Delete unused** removes audio in voices a
book doesn't play now. If you go back to such a voice later, it is made again.

**Audio on another drive**: the audio Kotoba makes doesn't need a fast disk, and can
be kept on a hard drive. On the Storage page, **Add drive** lists the
drives that are connected, or lets you choose a folder; Kotoba makes its own folder on it. Then choose whether new audio goes there, and whether
the audio you have moves there too. You can have several, and put books on different
ones: select them in the list and choose **Move…**. Click a drive to see only its books. Moving goes on in the background
while you listen, and after a restart. Exported audiobooks move along with their book;
the books themselves, your reading positions and the voice models stay where they are.
So do the files of an audiobook you added; only the parts Kotoba cut from them move.
Is a drive not connected? Its books keep their place and play again once it is back; Kotoba
doesn't make their audio again meanwhile. New books then use Kotoba's own folder. Removing
a drive from the list is possible once its books are moved off it. A backup
with audio needs all drives connected.

**Your own voices**: the Voice panel can make new ones, depending on the voice
model. With Kokoro and Kitten TTS, **Blend voices** mixes two to four of its voices.
With VoxCPM2 and Zonos 3, **Clone a voice** copies the voice in a recording (10 to
20 seconds of one person speaking, without music; only use a voice you have
permission to copy). With Zonos 3, **Change the pace** has a voice speak slower or
faster by itself, apart from the playback speed. With VoxCPM2, **Describe a voice** makes one from a description ("an older man,
gravelly and slow, slightly amused"): choose the language it reads, listen to a
few tries (each is a different voice) and save the one you like. **Listen** plays a
voice before you save it. They all need a name, and are listed under **My voices**; the bin icon deletes one that no book uses.

**GPU sharing**: there is no GPU mode to pick. Each book's audio mode
decides how far ahead it is made. Queued books are prepared one at a time,
with several engines on the same book while there is spare video memory
(the Queue page shows how many are running; Settings > Performance >
*Engines per book* can cap them), and Kotoba backs off when another app
needs the GPU. See [GPU sharing](configuration.md#gpu-sharing). To stop
background work, use **Pause all downloads** on the Queue page.

**Preparing only the rest**: for a book you are in the middle of, **Prepare**
asks how much: **From where you are**, which is chosen first and leaves out
the part you have already read, or the **Whole book**. If you go back to the
earlier part later, it is made while you listen, or prepare the whole book
then.

**Auto-rewind**: when you resume after a pause, playback jumps back a
little so you pick up the thread: nothing after under 10 seconds, 3 s after
10 seconds to 5 minutes, 10 s after 5 minutes to an hour, 20 s after more
than an hour. Reopening a book and pressing play also rewinds 20 s (unless
you are at the very start). The desktop lands on the start of the sentence it
falls in; the phone does too once that chunk's word timings are loaded, else
it rewinds by plain time. It never goes back past the start of the chapter,
and if you seek, skip a sentence or chapter, or otherwise move the spot while
paused, nothing is rewound. It applies to Space, the play button, the
media keys, the lock screen and Bluetooth buttons alike. Turn it off with
**Rewind a little when resuming** in Settings (Playback on the
desktop, Listening on the phone); it is one global setting (`auto_rewind`),
cached on the phone so it works offline. It can be changed on the phone
offline too: the change reaches the desktop the next time the phone
connects (and wins over a change made on the desktop meanwhile).

**Skip buttons**: the player bar has a skip-back and a skip-forward button
either side of play/pause (the arrow shows the number of seconds); `J` / `L`
and the OS media keys do the same on the desktop. Choose 10, 15, 30, 45 or 60
seconds for each direction (defaults 15 back, 30 forward) under **Skip back**
/ **Skip forward** in Settings, Playback. They are global settings
(`skip_back_s`, `skip_forward_s`), applied at once. The phone always skips 15
seconds, back or forward: in the player, the notification, on the lock screen
and with a headset's or car's next / previous buttons. None of them changes
chapter; for that, open the player and pick one under **Chapters**. Skipping moves by seconds of real listening time, so
at 2x a 30 s skip covers a minute of the book.

## Learning a language

Read and listen to a book in the language you are learning, with a language
you already read next to it. Each book is either a normal book or one to learn
with, and opens that way from everywhere. No other book changes.

Start with **Add book… > Language book**, or **Add to
Languages…** in the menu of a book you have. With your
first such book **Languages** appears in the sidebar, with **Books** and **Words**. **Books** has
exactly the books you learn with (they are in **All books** too), with how each
translation is doing and how many of the words you know, and **Add book…** for
the next one. **Words** has the words you saved.

The dialog to add a book has two places next to each other: the book in the
language you are learning, and the same book in a language you read.

- **You have both**: drop the two files (PDF, EPUB) on the **Books**
  page or the dialog at once. Kotoba reads them and sees which is which, by the languages you
  read. You can also fill the places one by one, with a file or a book from
  your library, and swap them with the arrows. If it got a language wrong,
  choose the right one under the book.
- **You have one**: choose **Use a machine translation**, or **Add without a
  translation**: looking up words and the listening modes work too.

Then it shows how the matching or translating is coming along, and offers the
dictionary for that language. **Start reading** works at once; the
translation comes in when it is there. When hardly any sentences match,
Kotoba says that these don't look like the same book, and you can choose
another.

The menu of a book you learn with has **Translation…** to change the
translation or correct it, and **Remove from Languages**, which makes it a normal
book again and keeps its translation and your words. In the open book, **Learn
Spanish with this book** under the translation button does the same, and turns
it back on. A normal book has that button when it is in a language you don't
read and a voice speaks. Which languages you read is set in **Settings > Book languages**.

- **The book in another language**: Kotoba matches the chapters and then the
  sentences. The first time it downloads a model for this (485 MB). Under
  **Chapters** you can correct a chapter that was matched wrongly. For one sentence, right-click it and
  choose **Correct the translation…**. Your corrections are kept when the
  books are read in again.
- **Machine translation**, for when you have no such edition. It is made on
  your computer (the model is 3 GB) and takes half an hour to a few hours for
  a novel. You can read what is done meanwhile. It is clearly worse than a
  published translation, most of all from Chinese and Japanese.

The translation button at the top of the open book shows it **Beside** the
text, **Under** each sentence, or **On tap**: hidden until you click the button behind a
sentence. **Beside** keeps the two in step: a
sentence starts on a new line where they would drift apart. A long sentence goes in parts, cut at its commas, and so does its
translation; a book you added before this gets them when you re-extract it. How
well two editions match depends on the translation. A free or
shortened one has sentences without a counterpart.

**Words.** In a book you are learning from, a click on a word opens what it
means, with its base form and, for Chinese and Japanese, its reading. With an
edition or a translation, **In this sentence** shows which word of it says the
one you clicked, and that one of its meanings is on top, marked *here*. With
"probably" the dictionary doesn't confirm it, so take it as a good guess;
often a translation has no single word for it, and then Kotoba says that.
Below the meanings are its kanji or characters and other sentences with it,
from the dictionary and from the chapter. How much there is depends on the
dictionary: Japanese has the most. When it
is part of a saying or a longer word there, that comes first. The speaker
button says just the word. The first time, Kotoba offers to download the
dictionary; Chinese words are only told apart well once it is there. When
there is none in your language it falls back to English and says so. **Save** keeps the word
with its sentence and translation; you can add a note. Say how well you know
it with **New / Learning / Known**. For Chinese and Japanese, **Not the right
word?** splits a word or joins it with the next.

**Where a click starts reading.** Until a book has been read aloud since you
opened it, a click in the text starts there; the note above the text says so,
and **Look up words instead** skips it if you only want to read. From then on
a click looks the word up. To read on from another place, press ▶, which
appears in the margin beside the line under your mouse. Double-clicking a
word, or **Read from here** in its popup or the right-click menu, starts at that word. With **Click a word to look it up** off, one
click does it.

The word under your mouse lights up: that is the one a click looks up. With an
edition or a translation next to it, the same word lights up there too, and
the other way round. While the book is read out loud, the translation shows
the whole sentence. A dotted line means "probably"; when Kotoba isn't
sure enough, only the sentence lights up. Turn it off with **Show the same word
in the translation**.

**JLPT level under words**, for Japanese: the line under a word shows how hard
it is, from N5 (easy, green) to N1 (hard, pink). The colours are listed below
the switch, and the popup of a word says its level too. Names are purple. Particles,
endings and numbers have no line, and neither has a word that is not on the
lists. There is no official list, so take the level as a good guess.

**Languages > Words** lists what you saved. Hear a word or its sentence,
open its book at the sentence, or choose **Export** for an Anki deck with the audio of
each sentence, or a CSV file. Kotoba has no flashcards of its own.

**Colour new and learning words** marks them in the text. The library shows
how much of the words of each such book you know. **I know them all** marks a
chapter's new words as known at once.

**Pace.** Click the speed in the player bar, or the same button, to choose how
fast the book is read:

| Pace | What you hear |
|---|---|
| Very slow | 0.6x |
| Slow | 0.75x |
| Relaxed | 0.9x |
| Normal | As the voice reads it |
| Fast | 1.25x |

It is remembered for each language, and you can still move the speed. The
turtle button (`S`) says the current sentence again slowly; press it again to
hear it slower still, and once more for slowly again.

**Listening.** Under the same button: **Pause after a sentence**, **Say each
sentence** 2, 3 or 5 times, and **Read the translation out loud too** (needs a
voice that speaks that language). To repeat a part, select it, right-click
and choose **Repeat the selection**.
A change counts at once, also in the middle of a pause. Going on past the repeated part ends the
repeating.

**From the phone** you add a book the same way: **+ > Add a language book**
in its Library, or **Add to Languages…** in a book's menu. **Choose both files**
takes the book in two languages at once and Kotoba sees which is which; you can
also take either of them from the library, or have a machine translation made.
Your computer does the work, so it has to be in reach; it goes on when you put
the phone away. **Translation…** in the book's menu shows how far it is, and is
where you choose another one.

**On the phone** the translation stands under the text, also offline for a
downloaded book. Tapping a word looks it up on the computer, so it needs the
connection; without it, a tap reads from there as always. The listening modes
are in the **Aa** sheet of a book you stream or downloaded (not of an M4B or
MP3 file), and **Settings > Saved words** has your list.

Kokoro, Zonos 3 and VoxCPM2 read Chinese and Japanese. Kokoro is what a book
starts with. Its makers rate those voices below the English ones (Japanese a
C, Chinese a D), so listen to the others too and choose the one you like for each language in
**Settings > Voices**.

## Phone voice

Without your computer the phone plays the audio saved on it. For everything
else there is the **phone voice**: Android's own text-to-speech reads the book,
on the phone itself. It is plainer than Kotoba's voices, but works offline and
needs nothing prepared.

- **When it reads**: Settings > Listening > **Phone voice** on the phone.
  **When the computer's audio isn't available** (the default) uses it for a book
  with no audio on the phone, and where the saved part of a download ends.
  **Always** uses it for every book, except for audiobook files (M4B, MP3) you
  downloaded. **Off** never does.
- **Which voice**: the same screen lists the voices on your phone for the
  languages in your library, each with a play button. **Get more voices** opens
  Android's text-to-speech settings, where you can install others.
- The player shows **Phone voice** while it reads. When prepared audio is there
  again, it offers **Switch back**; it never changes voice by itself.
- **Any book, after connecting once**: while connected, the phone saves the text
  of every book in your library, also those you never opened. Text is small
  (about a megabyte for a novel). Books without any audio on the phone then show
  up in the offline Library too.
- Words are marked as they are read if Android's engine reports them, else the
  sentence. Parts the book is set to skip are skipped.
- Your place syncs by sentence, so you can go on with another voice, on the
  phone or the computer, from the sentence you stopped at.
- Voices that need an internet connection send the text to a server. Kotoba
  doesn't offer those.

## Reading an EPUB without the computer

**With no computer at all**, choose **Add a book** on the app's first screen, or
open an EPUB with Kotoba. It goes straight into the Library. You can pair later
under **Settings > Pair with your computer**: the books on the phone stay, with
your place and bookmarks. Other files, such as PDFs, are kept and sent once you
pair.

**With a paired computer**, open or pick an EPUB while it is out of reach, and the
Library shows it under the files waiting to be sent, with **Read on this
phone**. The phone takes out the text itself and the
[phone voice](#phone-voice) reads it, also when that is set to **Off** for your
other books. Chapters, read-along, pictures, bookmarks and your place in the
book all work.

- Such a book is marked **Only on this phone**. Hold it, or tap ⋮, for **Send to
  computer** and **Remove from this phone**. Removing it also removes your place
  and bookmarks in it.
- The file still goes to your computer when it's in reach. That gives a second,
  separate book in your library, with Kotoba's own voices. Your place and
  bookmarks aren't carried over to it.
- Notes, front matter and printed contents pages are skipped. The computer reads
  difficult books better: it also knows a book's own styles and lets you correct
  the text.
- EPUBs with copy protection (DRM) can't be read. PDF, Word and other files need
  the computer.

## Choosing a voice on the phone

The top of the phone's player shows which voice is reading. Tap it to choose
another:

- **Ready on this phone** works without your computer: the voice you downloaded,
  with how much of the book is saved, and the phone's own voices (see
  [Phone voice](#phone-voice)). A phone voice you choose here stays the voice of
  this book until you choose another.
- **Needs your computer** (folded) has Kotoba's other voices. With the computer
  in reach it starts preparing the book in the one you choose. Out of reach, the
  phone keeps your request, also when the app is closed, and sends it at the next
  connection. **Cancel** takes it back before that.

Audio saved on the phone is never given up for a voice that isn't there yet: it
keeps playing until the new voice is complete on the phone, which takes extra
space meanwhile. The player then offers **Switch**; otherwise the new voice takes
over when you close the book. Either way you go on at the same sentence. A book
without saved audio changes to the computer's new voice right away.

Tap the star to keep a voice at the top of its list. The play button plays a
sample; one you have played before also plays offline. Favourites stay on the
phone. Audiobook files (M4B, MP3) have one fixed voice, so there is no list for
those.

## Bookmarks and notes

Bookmark a sentence to come back to it, optionally with a note. A bookmark
keeps the sentence's text, not just a time, so it still makes sense in the
list.

**On the desktop**
- Press `B` (or the bookmark button beside the book's title in the player
  bar) to bookmark the
  sentence being played. Right-click any sentence in the text for
  **Bookmark** or **Bookmark with note...**; select several sentences first
  and right-click inside the selection to bookmark them as one passage.
- Bookmarked sentences are underlined and get a small ribbon in the left
  margin; click the ribbon to edit the note or delete the bookmark.
- The **Bookmarks** button in the top bar (next to Chapters) lists the whole
  book's bookmarks in reading order with quote, note, chapter and date.
  Click one to jump there; **Edit** / **Delete** change it. **Export notes**
  saves quotes and notes, grouped by chapter, as a Markdown file.

**On the phone**
- The **Bookmark** chip on the player screen saves a bookmark at once (it
  works offline); **Add note** in the confirmation opens a note sheet.
- The book screen lists the book's bookmarks. Tap one to play from there; the
  menu on each row edits the note or deletes it.
- Bookmarks are kept on the phone and sync with the desktop whenever they are
  connected, in both directions (the most recent change to a bookmark wins;
  deletes sync too). A bookmark made offline gets its quote from the desktop
  the next time it syncs if the phone did not have the text at hand.

**After a re-extract**: sentence numbers can change when a book is
re-extracted, so Kotoba looks each bookmark's passage up again (same place if
the text is unchanged, otherwise the nearest identical sentence, otherwise a
close match). A passage that can't be found is kept and marked "Can't find
this passage" instead of being dropped.

Out of scope for now: audio clips and sharing.

## Listening stats

Kotoba keeps a private record of how much you listen: per day, per book,
books finished and your current streak. No badges, no goals. It is local
data like everything else.

**On the desktop**, **Stats** in the sidebar (under Other) shows, for the
last 7 or 30 days: the time listened (and, when you listen faster than 1x,
how much book that covered: an hour at 2x is two hours of book), a bar
chart with one bar per day (hover a bar for the exact time), a list of books
by time listened, the number of books finished this year and the current
streak (consecutive days with at least a minute of listening; today doesn't
break it until the day is over). **Clear listening history** at the bottom
(it asks first) deletes every session and forgets when books were finished.

**On the phone**, Settings > Listening shows today and the last 7 days of
listening on that phone, with a bin that clears the phone's copy.
Sessions are recorded offline and sent to the desktop whenever it is
connected, so they also appear in the desktop's Stats. Clearing the desktop
history does not clear a phone's own copy, and the reverse.

How it is counted: a listening session is one stretch with one book. It ends
after more than 2 minutes of pause, when you switch books, when a sleep
timer stops playback, when the book ends, or when the app closes. It is
saved every minute while playing, so a crash loses at most a minute, and each
session has a unique id, so syncing twice never counts it twice. Stretches
under 5 seconds are ignored. A book counts as finished when you mark it
finished or when playback reaches its end.

## When audio gets generated

Nothing is synthesized just because a book exists or was opened. Audio is
generated in exactly two situations:

- **While a document is playing.** Press play and the scheduler
  forward-fills ahead of the playhead (the reader posts priority requests
  as it goes; pausing, closing the document or navigating away stops it;
  the server also expires the "playing" mark on its own after ~15 min
  without a request). What's already generated stays cached, so the next
  play of the same passage is instant.
- **Books you opt in.** Each library card has a *Generate* button (*Stop*
  while active, with a "generating" badge) that sets the document's
  `background_synthesis` flag (`PATCH /api/docs/{id}/settings`), and the
  Library tab has **Generate all** / **Stop all** (`POST
  /api/library/background-synthesis`) for every ready library book. The
  scheduler then works through those books whether or not anyone is
  reading, as fast as free video memory allows. The card's "N% generated" bar
  tracks progress; the button disappears at 100%.

Newer builds also have a per-book **audio mode** control in the reader's
top bar (stream, save, full; see
[ADR 33](architecture/decisions/0033-per-book-audio-mode.md)): *stream*
keeps only a 15-minute lookahead and deletes the audio afterwards, *save*
(the default) keeps the same lookahead and keeps the audio, *full* puts the
book in the generation queue.

Generated audio lives with the document in `data/docs/<id>/audio/` (per
engine/voice/speed) and is never regenerated unless the text changes
(re-extract) or you run `just prune` (source setup only). Where `data/`
is: see [configuration](configuration.md#where-data-lives).

## Exporting audio (M4B/MP3)

The Download button opens a dialog to export the whole document as an M4B
(with chapters) or MP3. Exports are always produced at 1.0x, regardless of
the document's live playback speed: 1.0x is cheaper to synthesize (no
`ffmpeg atempo` derivation pass) and lossless, and every audiobook app
already has its own speed control. A book in several voices asks whether you
want it as you hear it or in one voice. Exports are written to
`data/docs/<id>/exports/`.

## Changing things with Claude Code

On Linux you can let a coding agent such as Claude Code work in Kotoba: "put my
Japanese books in one collection", "fill in the missing authors", "read new
books at 1.2x". Kotoba teaches Claude Code how by itself: open Kotoba, start a
new Claude Code session and ask. What changes shows in Kotoba's window straight
away.

It can always look up your books, collections, queue and settings. Changing them
is off until you allow it, in `~/.config/Kotoba/agent.json`:

```json
{ "write": true }
```

Claude Code asks you the first time and can write that file for you. It counts at
once; delete the file to turn it off again.

It works through a command, `kotoba`, which you can use yourself too:

```bash
kotoba books list --language ja
kotoba collections create "Japanese" "Kokoro" "Botchan"
kotoba books edit "Kokoro" --author "Natsume Sōseki"
kotoba config set speed 1.2
kotoba --help
```

It can change collections, book details, voices, speed, the queue and most
settings. It can't delete books, read their text, or change your library
folder, backups or phones. If you use **A folder for each collection** or have
files named after their books, changing collections or titles moves or renames
those files, as it does in the app.

Kotoba itself still sends nothing anywhere. The agent does: your titles,
authors and settings go to the company that runs it when it looks them up.

The command is `~/.local/bin/kotoba` (or, if you have another program called
kotoba, only `~/.local/share/kotoba/agent/kotoba`), and the instructions for agents are
`~/.claude/skills/kotoba` and `~/.agents/skills/kotoba`. Don't want them? Delete
them: Kotoba doesn't put them back. They also stay behind when you uninstall
Kotoba.

### From the library folder itself, or a sandbox

A coding agent in a sandbox sees only the folder you start it in, so it can't
use that command. So Kotoba also keeps what you can organise in a hidden folder in
your library folder:

```
.kotoba/collections.json   your collections and their books, in order
.kotoba/books.json         each book's title, author and series
.kotoba/settings.json      how new books are read: voice, speed, what to skip
.kotoba/status.json        whether Kotoba could use the last edit
.kotoba/previous/          each file as it was before the last edit
.kotoba/skill/             tells Claude Code how this works
```

Start Claude Code in your library folder, sandbox or not, and say "make
collections for my books". It edits `collections.json`, and Kotoba follows
within seconds, or when you open it next. Change a collection in Kotoba, and the
file changes too. When both changed, both changes are kept.

- Claude Code finds the instructions through `.claude/skills/kotoba-library`,
  which Kotoba puts there the first time. Delete it if you don't want it:
  it isn't put back.
- A file with a mistake in it changes nothing. Kotoba says what is wrong in
  `status.json` and under the switch in Settings.
- Nothing in these files can delete a book. With **A folder for each collection**
  or **Keep the folder tidy** on, a change does move or rename book files, as it
  does in the app.
- Books that aren't in your library folder (see **Uploads**) aren't in the files
  either. They stay in their collections.
- Choose the folder on another computer and its collections are
  added to the ones you have there. Titles you corrected and settings don't come
  along: for those, use a backup.
- Two computers that share the folder have the same collections. Titles, authors,
  series and settings stay each computer's own: `books.json` and `settings.json`
  show those of the one that wrote them last, and an edit there counts on the
  computer that sees it first.
- After you restore a backup, the backup counts: the files are written again.
- Anything that can write in your library folder can change these things, also
  another computer that shares it. Don't want that? Turn off **Settings > Storage >
  Collections as files**: the files stay, but do nothing any more.

## Backing up and moving to a new computer

In the desktop app, **Settings > Backup** saves your library in one file and
brings it back.

**Back up…** asks where to save the file. In it are your original book files,
reading positions, finished books, bookmarks, collections,
listening stats, settings and the voices you made yourself (blends, described
and cloned voices, and voices at another pace). Text, covers and pictures are
left out to keep the file small: after a restore Kotoba reads them from your books again, which
can take a while for a big library. A book you open goes first. Two things are
optional:

- **Prepared audio** (and finished exports) can be large. Books that have it also
  bring their text, so they play right after a restore. Without it, books are
  prepared again after a restore; those you had prepared in full go back in
  the queue by themselves.
- **The files in your library folder.** Kotoba keeps its own copy of every
  book, so you only need this to bring the folder itself along.

You can keep listening while it works. Not in the backup: downloaded voice
models, logs, the phone pairing, and the choices for light or dark and for the
graphics card. The file isn't encrypted, so keep it somewhere safe. A disk
formatted as FAT32 can't hold files over 4 GB; use exFAT for a large backup.

**Restore…** first shows when the backup was made and what is in it.
Restoring **replaces** everything in Kotoba; it doesn't add to what is there.
The one exception is the voices you made: those on this computer stay, and the
ones in the backup are added.
Your current library stays as it is until the backup has been unpacked and
checked, and Kotoba has restarted. If something goes wrong, or you cancel, you
keep the library you had. There has to be enough disk space for both for a
moment.

To move to a new computer:

1. On the old one, choose **Back up…** and save the file to a USB disk.
2. Install Kotoba on the new one, the same version or a newer one.
3. Choose **Settings > Backup > Restore…** and pick the file. Check the library
   folder it suggests, or choose another inside your home folder. Files that
   are already there are never replaced.
4. Restart when Kotoba asks, then pair your phone again.

(In the Docker/source setup: stop Kotoba and copy the `data/` folder.)

## Phone companion

The Android companion app plays your library on the phone. It can also be used
[on its own](#reading-an-epub-without-the-computer), for EPUBs. It pairs with
the desktop app once by scanning a QR code and afterwards reconnects on its
own over your local network. The desktop app lists paired phones and can
revoke them. Traffic goes over HTTPS with a pinned self-signed certificate
whose fingerprint travels in the QR code; the desktop app connects out to
the phone, so it opens no listening port itself.

Use the same version of Kotoba on both: the phone's Settings says so when they
differ, and which of the two is older. **Settings > About** on the phone
checks GitHub for a new version when you tap **Check for updates**, or once a week if
you turn that on.

Books downloaded to the phone play without the computer: chapters, skip,
speed, sleep timer, bookmarks, read-along text and the listening settings all
work offline. Offline the Library shows only the books on the phone (fully
or partly downloaded), under *Offline · showing books on this phone*; its
shelves, search and Continue row look at those books only. Back in reach of
the computer, the whole library is there again. A book still downloading plays the parts already on the phone
and skips the ones that aren't; past the last saved part it waits for the
computer. Saving as MP3/M4B and sending books need the computer. An EPUB can be
read without it: see [Reading an EPUB without the
computer](#reading-an-epub-without-the-computer).

For only a few chapters, open the book, tap ⋮ and choose **Save some
chapters**. The chapter you are in is selected already; add the ones you want
and pick M4B or MP3. Your computer makes one file of them, and only has to
prepare those chapters. In Downloads the file has its own line, such as
"Chapters 4-5", and the player says it too. It doesn't count as the whole
book: the Library opens the whole book as long as it can, and the chapter file
only when the computer is out of reach and nothing else of the book is saved.
Where you are in it is kept with the book, so you can go on from there later.
Kotoba on the computer has to be newer than 0.2.0.

When a downloaded book gets another voice on the computer, the phone downloads
it again in that voice. The voice you have stays and keeps playing until the
new one is complete, so the book takes extra space for a while. If the book is
open in the player by then, the new voice starts once you open another book or
restart the app.

While the player shows the read-along text and the book is playing, the
phone's screen stays on, so it doesn't go dark while you read: for up to
15 minutes since you last touched or scrolled the player (each touch starts
the 15 minutes over), so a phone left playing overnight still goes dark.
Pause, hide the text (**Text**) or close the player and the screen turns off
as usual.

Scroll the text away from the voice and **Back to current** appears under it,
once you have played the book since opening it: if you only read, it stays away.
Its **×** makes it a small button in the corner, which still takes you back.

The app is `Kotoba-<version>.apk` in the same GitHub Release as the desktop
packages, in every release after 1.1. After that it updates from inside:
**Settings > About > Check for updates**, then **Install**. **Check once a week**
puts a dot on Settings when there is a new version. **Show test builds** also
offers what's coming next, before it is released, and makes that check a daily
one. Use the same test build on your computer. Android doesn't install an older
version over a newer one: to go back to a release before the next one is out,
uninstall Kotoba, which deletes the books on the phone.
[apps/mobile/README.md](../apps/mobile/README.md) walks through installing,
pairing and building it yourself. The design is in
[phone-companion-plan.md](phone-companion-plan.md) and
[ADR 32](architecture/decisions/0032-phone-companion-lan-listener.md).
