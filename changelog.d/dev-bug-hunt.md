- **The mini player asks about the computer's newer place too**: opening the
  book from it, or pressing its Play, went on at the phone's place and then
  replaced the newer one of the computer. It now asks where to continue, as
  the book's card in the Library does. So does Play on a player that was left
  open. Once answered, it doesn't ask again for the same place. (Phone)
- **The player shows the book that plays** when your computer opens another
  one on the phone, or after "Tap to play here", with the player open. The page
  went blank until you closed it. (Phone)
- **A book you listened to without your computer is under Continue** as soon
  as you close or pause it. The Library still said "Not started" or "Only on
  this phone" until you went to another tab and back. (Phone)
- **An empty Downloads page fits with the phone on its side or with large
  text**: it scrolls now. Its button was cut off. (Phone)
- **Hidden notes in an EPUB are no longer read aloud**: comments, scripts and
  styles inside the text of a page were shown and spoken as part of the book
  ("H2 anchor" before every poem of one *Leaves of Grass*). For a book
  you already have, choose Re-extract text in its menu. (Import)
- **A formula in an EPUB is read once**: books made with pandoc also have its
  LaTeX source beside it, which was shown and read after the formula. For a book
  you already have, choose Re-extract text in its menu. (Import)
- **A PDF of three pages keeps its title, headings and last lines.** They were
  taken for text that repeats on every page and left out; with one line per
  page, the PDF couldn't be added at all. (Import)
- **A PDF with a wrong character code can be added**: the import stopped with
  "chr() arg not in range(0x110000)". The character is left out now. (Import)
- **A title or name that is wrapped in the file is on one line**: the line
  break and its indentation stayed in the title, author, series and chapter
  names, and in the names and tags of exported files. (Import)
- **Chapter numbers from XXX on are read as numbers** in English: "Chapter XLI"
  is now "Chapter forty-one". From thirty on, the voice got the letters. Books
  you already have are corrected too. (Voice)
- **Times written with a dot are read as times** in English: "10.30 p.m." is now
  "ten thirty", no longer "ten point three". Books you already have are
  corrected too. (Voice)
- **"2:30-3 p.m." is read as "two thirty to three"** in English. It came out as
  "two thirty-three", and a score of 20-5 as "twenty-five". Books you already
  have are corrected too. (Voice)
- **"2 1/8" is read as "two and an eighth"** in English, not "and a eighth".
  Books you already have are corrected too. (Voice)
- **"For my part I think" keeps its "I"** in English: after words such as part,
  book, war and table it was read as "part One think". Books you already have
  are corrected too. (Voice)
- **"Chapters II and III", "Letter II" and "Psalm XXIII" are read as numbers** in
  English. They were read as "Chapters the Second and I I I" and "Letter the
  Second". Books you already have are corrected too. (Voice)
- **More years before 1500 are read as years** in English: "30 May 1431",
  "(1343–1400)", "between 1066 and 1087", and the second one of "from 1066 to
  1087", which ended in "one thousand and eighty-seven". Books you already have
  are corrected too. (Voice)
- **Prepared shows every prepared book**: its count and the filter left some
  out, other ones each time you opened the library. (Library)
- **The Prepared filter works when it is still on from last time**: the library
  opened with "No books match these filters". (Library)
- **Completed lists every book that was just prepared**: one that finished while
  you were on another page was missing until you reloaded. (Queue)
- **The sidebar button's tooltip names the right key**: Shift+B. It said B,
  which makes a bookmark. (Reader)
- **"Choose a library folder" opens Settings where you set it.** It opened on
  Voices. (Library)
- **No more "ApiError:" in front of what went wrong** with the library folder,
  an export or deleting a bookmark. (Settings, Export)
- **The stop timer goes along when you jump to another chapter** with "End of
  chapter" on. From the last part of a chapter, the jump stopped playback.
  (Player)
- **The sleep timer goes along to a later chapter too** with "End of chapter"
  on: going there stopped playback at once. (Phone)
- **A book whose audio failed because ffmpeg or espeak-ng wasn't installed goes
  on once it is**, also after a restart. Its parts stayed on "Synthesis failed"
  for good. (Player)
- **Retry in the player really tries again**: it only asked for the audio once
  more, and a part Kotoba had given up on stayed failed. (Player)
- **The voice can be installed behind a web proxy**, and with a VPN that gives
  every site an address of its own (fake-IP DNS, as in Clash). Its last small
  download was refused each time, so nothing could be read aloud. (Setup)
- **Kotoba no longer contacts Google when it opens**: the browser inside it
  asked for a spelling dictionary. Text fields no longer underline English
  spelling mistakes. (App)
- **A double quote in a file name stays one**: *The "Best" Book.txt* was added as
  *The %22Best%22 Book*. (Library)
- **`scripts/update-app.sh` builds with the Electron of the new version.** It
  kept the one of the first version you built with it. (Development)
- **"Play here" no longer leaves an empty screen** when you tap it twice or go
  back right after it: the page under the computer's remote closed too. (Phone)
- **Every button can be reached with the phone on its side** in the computer's
  remote, the speed sheet, "Save as audio file" and More for selected books.
  The sheets were cut off at the bottom and now scroll. (Phone)
- **A bookmark's note stays above the keyboard** with the phone on its side or
  with large text, and Save can be scrolled to. (Phone)
- **Back on the pairing page stops looking**, as Cancel does. It went on for
  2 minutes: your paired computer stayed out of reach that long, and a pairing
  made meanwhile was undone. (Phone)
- **Every copy of a book goes on where you left off**: an audiobook file opened
  without your computer started at the beginning when you had listened by
  streaming or with the saved audio, and then replaced your place on the
  computer too. (Phone)
- **Bookmarks and notes stay with a book you deleted on your computer** but
  still have on the phone. They disappeared from the phone at the next
  connection, notes included. They go to the computer when you restore the book
  from its Trash, and so do your place in the book and the time you listened,
  which were lost. (Phone)
- **A book restored from the Trash has its bookmarks on the phone again**, also
  when the phone connected while the book was in the Trash. So do bookmarks that
  come back with a backup after you deleted them. (Phone)
- **A book to match or translate goes on after it was in the Trash**: if its
  turn came while it was there, it said "Next in line…" after you restored it,
  until Kotoba was restarted. (Learning)
- **A book you add, delete and restore right away is put in the library folder.**
  If it was read in while in the Trash, its file only got there with the next
  sync. (Library)
- **"Section 2.10" is no longer read as 2.1**: the zeros at the end of a decimal
  are read too ("two point one zero"), also in "Python 3.10" and "Table 4.20".
  For a book you already have, choose Re-extract text in its menu. (Voice)
- **Export makes a new file when the book reads differently now**: after you
  changed what is skipped, the book's language or its title, it offered the
  earlier file as "a matching export". "Save as audiobook file" on the phone took
  such a file too, also one in an earlier voice. (Export, Phone)
- **Edit details only changes what you typed**: saving an author while the book
  was still being read in put the file name back as its title, for good.
  (Library)
- **Kotoba says so when something in a book's menu, a bookmark or the speed
  couldn't be changed.** Re-extract text, Mark as finished, the queue, Remove
  from Languages, bookmarks and the speed did nothing, without a word. (Library,
  Player)
- **An export without ffmpeg says that it isn't installed**, also when all of the
  book's audio is there. It said "[Errno 2] No such file or directory". (Export)
- **A resumed export takes the place of the stopped one**: the old row stayed in
  the list, with a Resume that made the same file once more. Retry does the
  same. (Export)
- **Kotoba opens again when you start it right after closing it.** While the old
  one was still stopping, nothing happened, and a book you double-clicked then
  was not opened. (Desktop)
- **Double-clicking a book twice opens it once.** The second time counted as
  opening several files, which put the book in your library for good, while the
  bar above the text could still say it wasn't there. (Desktop)
- **A short book becomes Finished on the phone** when you have heard all of it:
  one you added there, and one of your computer heard with the phone's own
  voice. It stayed at 94% or so, and "In progress". So did a book that ends in
  notes, which are not read; one of those that you already have has to be added
  again. (Phone)
- **Search on the phone ignores accents in every script**, as on your computer:
  "οδυσσεια" finds *Οδύσσεια* and "елка" finds *Ёлка*. A Japanese title stored
  with its marks apart is found too, and so is a file on its way to your
  computer. (Phone)
- **The phone sorts titles, authors and series as your computer does**: *Émile*
  stands at E instead of after Z, and *Band 2* before *Band 10*. (Phone)
- **Arabic, Hebrew and other right-to-left books run from right to left**, on
  the computer and on the phone. Paragraphs stood at the left, with the full
  stop on the wrong side, and a line with two scripts in it read in the wrong
  order. The same goes for a translation in such a language, and for titles,
  chapters, bookmarks, search results and saved words: the "!" of a Hebrew title
  stood at its beginning. (Reader, Library, Phone)
- **The phone says so when your computer didn't answer, also after you closed
  the player.** "Mark as finished", saving an audio file and moving a book to
  your computer failed without a word when you had gone back to the Library by
  then. (Phone)
- **A PDF keeps chapter headings that differ only in their number**: "Chapter 1"
  and "Chapter 2", "I" and "II", "Section 1", "Day 1" or a diary's dates. At the
  top of the pages they were taken for a line that repeats on every page, also
  when the chapter's other pages have its name in small type. Chapters called
  only "1" and "2" were taken for page numbers. The book had no chapters, and
  the headings weren't read. For a book you already have, choose Re-extract text
  in its menu, or on the phone add it again. (Import, Phone)
- **PDF pages with a few words are read from the PDF itself**, such as slides
  and short poems. They were taken for scans, which turned bullets into "e" or
  "¢" and "Zoë" into "Zoé", and lost the headings. For a book you already have,
  choose Re-extract text in its menu. (Import)
- **Older text files in Russian (also from DOS), Korean, Polish, Turkish, Greek,
  Arabic, Hebrew, Thai and other languages can be read**: a .txt or Markdown file
  from before Unicode became "Ãëàâà ïåðâàÿ" without a word. Add such a file
  again. (Import)
- **A title over more lines at the top of a Markdown file is read**, and so is a
  list of authors. The book was called ">". For a book you already have, choose
  Re-extract text in its menu. (Import)
- **The first sentences below "Chapter 1" are text in a .txt file**, also below
  "第一章". When they were short, they became part of the chapter's title. For a
  book you already have, choose Re-extract text in its menu. (Import)
- **"Chapter 1: The Door" is a chapter in a .txt file, also with its text
  directly below it.** Without a blank line there it was an ordinary paragraph,
  and the book had no chapters. For a book you already have, choose Re-extract
  text in its menu. (Import)
- **An exported book with a long Japanese or Chinese title can be saved**: the
  name suggested for the file was longer than Linux allows. It is shortened
  now. (Export)
- **A title that ends in a backslash stays as it is in an exported M4B**: the
  file's title got "artist=Kotoba" behind it. (Export)
- **Turkish words with a capital I are the same word as in small letters**:
  "Işık" and "ışık", "Ilık" and "ılık". The ones with a capital weren't found in
  the dictionary and stayed new after you marked them as known. (Learning)
- **Words in Arabic and Hebrew with vowel signs, and in Tamil, Bengali and Thai,
  are no longer cut into loose letters** in the list of words of a book you
  learn with. (Learning)
- **The spoken word stays in view in a long sentence or table**: one that is
  taller than the window was shown from its middle, far from where the voice
  was. (Reader)
- **Cancel stops preparing many books**: the dialog closed, but the rest of the
  books were still added to the queue, in the new voice if you chose one. The
  ones already added stay there. (Library, Storage)
- **A long title no longer covers the Listen / Read switch** in a small window:
  the cover and the title scroll below the top bar. (Player)
- **A long link in a bookmark's note wraps** in the Bookmarks panel. It was cut
  off at the edge. (Reader)
- **The window stays usable while a folder of books is read in**: with a few
  hundred books, the library didn't answer for half a minute to over two
  minutes. (Library)
- **The window comes back when its page crashes**: it stayed open and empty, and
  starting Kotoba again didn't help. If it soon crashes once more, Kotoba asks
  whether to load it again. (Desktop)
- **A file whose name can't be read says so**: opening one with an old name that
  isn't Unicode said that the file wasn't there any more. Rename it to open it.
  (Desktop)
- **A line break in a file name becomes a space** in the book's title. It was
  added as *new%0Aline*, or with the line break in it from the library folder.
  (Library)
- **A book you learn with stays on the Languages shelf** when you listen to it
  without your computer. It was gone from there until the phone was connected
  again. (Phone)
- **The phone reads EPUBs in an older encoding**, such as Windows-1251 or KOI8-R
  for Russian and ISO-8859-2 for Polish: their letters became "�" without a
  word. For one in an older Japanese, Chinese or Korean encoding it says that
  only the computer can read it. Add such a book again. (Phone)
- **Hebrew and Arabic PDFs can be read on the phone**: every line came out
  backwards, and many Arabic letters were missing. Add such a book again.
  (Phone)
- **A PDF whose pages are stored on their side can be added on the phone.** The
  phone said "There is no text in this book." (Phone)
- **Japanese PDFs in columns are read completely on the phone.** Characters at
  the top of the columns were missing, and the text wasn't cut into sentences.
  Add such a book again. (Phone)
- **A PDF that only limits printing or copying is not called copy-protected
  (DRM) on the phone**: your computer can read it, so it goes there, as a scan
  does. (Phone)
- **Words with their letters set apart in a PDF stay words**: they were read
  as "qui c k br own", or letter by letter on the phone. For a book you already
  have, choose Re-extract text in its menu, or on the phone add it again.
  (Import, Phone)
- **Text that an EPUB hides is not read**: a passage that the book's stylesheet
  hides was shown and spoken, and on the phone also one with "display: none" of
  its own. For a book you already have, choose Re-extract text in its menu, or
  on the phone add it again. (Import, Phone)
- **A book you mark as finished or rename on the phone changes on the computer
  at once**: the open library kept the old title and the book stayed in Read
  next until you went to another page. (Library)
- **A book open on the computer plays on after you change its voice on the
  phone** or with the `kotoba` command: it kept the old voice, and Play stayed
  at "Waiting for audio to be made…" until a reload. (Player)
- **The Storage page fits a small window**: beside the sidebar, Size and the
  delete button were past the edge, and a book in two voices broke out of its
  columns. (Storage)
- **"Keep my current library" keeps it as it was** after a backup was made ready
  to restore: the backup's books stayed in your library folder, and were all
  added the next time Kotoba opened. (Backup)
- **The screen overlay goes away when Kotoba quits or restarts** while it reads
  aloud, or when its page crashes. The last sentence stayed on top of every
  window for up to 90 seconds. (Desktop)
- **A book you open from your library folder before Kotoba has read it in is a
  library book**, with your place in it. It said "This book isn't in your
  library", and was there a second time, from its beginning, when Kotoba next
  looked in the folder. (Library, Desktop)
- **`kotoba books list` leaves out books that you only opened**, and the command
  doesn't put them in a collection: the app doesn't show them there, so it
  counted more books than the app. (Command)
