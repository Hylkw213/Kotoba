# Changelog

Notable changes, kept by hand. Newest entry first. The section for a
version is also its GitHub release notes (`scripts/release.sh`).

To add an entry, don't edit this file: add a file to `changelog.d/` (see
`changelog.d/README.md`). A release moves those entries in here.

## Unreleased

## 1.1.0 (2026-12-27)

- **Add a book to learn with in one go**: drop the same book in two languages
  on Language learning, and Kotoba sees which one you are learning from, matches them
  and shows how far it is. With only one of them, a machine translation is one
  click. It also tells you when the two don't look like the same book. (#325)
- **The right language for books with a wrong label**: a PDF printed from a
  browser often says it is in English whatever it is in. Kotoba now goes by the
  text when that is clearly in another language, so the book gets the right
  voice. Re-extract a book to correct it. (#325)
- **Add book…** is at the top of the whole library, not only in Language learning. The
  file goes into your library folder by itself; one you have already isn't added
  twice. Drop books on the page and they go the same way, into the collection
  that is open. (#325)
- **Uploads** only shows while some books aren't in your library folder. (#325)
- **Language learning** is called that everywhere, with its own icon, and says
  what it is. **Add book…** asks whether it is to listen to or to learn a
  language with, and each book shows its two languages. (#325)
- **All books** now really shows all your books: the ones you uploaded too, also
  under **Continue**. (#325)
- **Better dictionaries**: a word is explained in a few translations, the
  usual ones first ("history, story"), with every meaning one click away.
  Names, letters and rare senses no longer get in between. The dictionary
  comes by itself with the first word you click: a small one within seconds,
  then the full Wiktionary, for Spanish, French, German, Italian, Portuguese,
  Polish, Russian, Finnish and more; when that site is down, the small one
  does until it is back. Japanese words such as ほしぶどう are no longer cut in
  two, and a compound the dictionary lacks is explained by its parts. (#325)
- **A form of a word says what it means**: *esa* is "that", not "feminine
  singular of ese". Coarse meanings no longer stand among the first ones, and a
  Japanese word that needs a "not" keeps it. (#325)
- **The Words page is quick with thousands of words**: searching 8,000 of them
  took ten seconds, now a third of one. It opens at the language you last
  saved a word in, and while searching each language shows how many words match.
  (#325)
- A moment without connection no longer takes the translation off the page, and
  what changed meanwhile is caught up with. (#325)
- Files damaged by a power cut repair themselves: matched editions, saved
  translations and their caches are made again, and a broken dictionary asks to be
  downloaded again instead of failing on every word. (#325)
- Pause while the spoken translation is still being made stays quiet: it no
  longer starts talking a moment later, or over the next sentence. (#325)
- Cancelling an export of your words stops it, instead of reading on and saving
  the file anyway. (#325)
- **Chinese text files open**: `.txt` books in GBK, GB 18030 and Big5 are read;
  they were refused or came out as gibberish. (#325)
- **Books from Aozora Bunko open as books**: title, author and chapters are
  found, and the readings and notes in the text (`《…》`, `［＃…］`) are no
  longer shown and read out loud. The small readings above characters in
  Japanese e-books aren't read out twice any more either. (#325)
- Chinese chapters whose titles are ordinary lines (第二回 …) are found, and line
  ends in a Chinese or Japanese paragraph no longer leave spaces in the middle of
  words. For a book you already have: **Re-extract text** in its menu. (#325)
- Chinese and Japanese books with short chapter titles start at their first
  chapter; the first ones could be skipped as if they were empty. (#325)
- Common Japanese words have their usual reading above them: 私 わたし, 日本 にほん,
  明日 あした. 大分 (だいぶ) and a few others are no longer taken for names. (#325)
- When you correct the language of a book's other edition, its translation goes
  along: it is matched again and read out in the right language. (#325)
- Correcting one sentence of an earlier correction no longer undoes the rest of
  it the next time the books are matched. (#325)
- **Learn a language with a book**: read and listen to a book in the language
  you are learning with its translation beside it, under each sentence or on
  a click. Choose **Add to Language learning…** in its menu, with the same book in
  another language, and Kotoba matches the two sentence by sentence, or have it
  translated on your own computer when there is no such edition. Click a word
  to look it up in an offline dictionary, hear it, and save it with its
  sentence; **Words** in the sidebar has the list, and exports it to Anki
  with audio. For listening: a pause after each sentence, each sentence more
  than once, a part over and over, and the translation read out loud after
  it. New words can be coloured, the library shows how much of a book's words
  you know, and Chinese and Japanese get readings above the text. The phone
  has the translation, looking up words, the word list and the listening
  modes too. The books you learn with are together in the **Language learning**
  collection. Your other books stay as they are. (#325)
- **Chinese and Japanese voices**: Kokoro, Zonos 3 and VoxCPM2 now read both,
  with the spoken word highlighted. (#325)
- Making a book one to learn with, or a normal one again, now counts at once
  everywhere: for the book that is playing with the reader closed, and in the
  computer's window when you do it on the phone. (#325)
- A dictionary downloaded with an older version of Kotoba no longer breaks
  looking up words: Kotoba asks to download it again. (#325)
- Making a pair from files that are in your library already uses those books,
  instead of adding a second copy. (#325)
- Where the other book doesn't have a passage (a preface, a poem), Kotoba
  translates it itself and says that it did, instead of leaving half the page
  empty. Books paired before get this too. It asks first when the translator
  still has to be downloaded. (#325)
- In a narrow window the library's search and the reader's learning menu stay
  inside it, and **Repeat this sentence** follows the voice again after you
  scrolled away. (#325)
- Machine translations no longer make up how a sentence or a chapter title goes
  on. (#325)
- The reader fits in a narrow window (half or a third of a screen): its buttons
  and the player's no longer lie over each other. (#325)
- The list of saved words: taking a word off can be undone, the page works in a
  narrow window, and a meaning is no longer saved twice ("five, five"). (#325)
- Big books: the Translation dialog of a book with hundreds of chapters opens
  and scrolls without a hitch, and a preface is no longer put beside another
  text that happens to stand in the same place in the other book. (#325)
- A very long sentence is highlighted, clicked and repeated in parts, cut at
  its commas and semicolons. The voice still reads it as one. Books already in
  your library get this when you re-extract them. (#325)
- **A word that can't be looked up says so**: with a **Try again** button, in
  the word's popup and above the text when no word can be. Before, a click
  could do nothing or jump to that place. The same on the phone. (#325)
- **The same word lights up in both languages**: point at a word and see which
  one it is in the translation, or the other way round. (#325)
- **Choose your pace in a language you learn**: from very slow to faster than
  normal, without silences between the words. The turtle button (`S`) says one
  sentence again slowly, and pressed again slower still. (#325)
- **Phone: add a book to learn with**: **+** in the Library takes the same book
  in two languages at once (or one from your library, or a machine
  translation), and shows how far matching or translating it is. A book's menu
  has **Add to Language learning…** and **Translation…**, and the Library a **Language learning**
  shelf. An open book gets its translation as soon as the computer has it.
  A book you add is in the phone's own Library at once, with its translation
  for when the computer is out of reach. A book that is only on the phone can
  be put in Language learning too: it is sent to the computer for it. (#325)
- **Learning on the phone, smoother**: the book is quiet while a word is open
  and goes on after; a word in a sentence of several parts is looked up and
  saved with the whole sentence; names are told from verbs; and a translation
  that comes in late no longer pushes the text away. (#325)
- **Pauses that stay quiet on the phone**: headphones pulled out or a call during
  a learner's pause no longer start the book again, and the lock screen shows the
  right place. (#325)
- **Saved words on the phone** refresh when the computer comes in reach, show
  which ones you know, and say when one can't be read out loud. (#325)
- **Learning without the computer**: a downloaded book resumed out of reach
  keeps its translation, paces and turtle; books that aren't downloaded keep their
  translation too. (#325)
- The sleep timer fades the spoken translation along with the book, and the text
  stays at the sentence when the phone's text size changes. (#325)
- **Get a dictionary from the phone**: a tapped word whose language has no
  dictionary yet offers to get it, shows how far it is and then the meaning,
  instead of sending you to the computer. A download that fails says that
  there is no internet connection, not the system's code for it. (#325)
- A book put in Language learning, or taken out of it, on the computer changes on the
  phone at once, also while it is open there. (#325)
- **Phone:** a word saved from the phone no longer has the same meaning twice,
  and a passage that a machine translated because the other edition lacks it
  says so in the word's sheet. (#325)
- **Read from here starts at the word you picked**, in its popup and in the
  right-click menu, not at the start of its sentence. It could also start
  several sentences too early, when the audio of that place was loaded but
  the times of its words were not. (#325)
- Going back in a book no longer makes it fall silent for a few seconds
  shortly after. (#325)
- **Start reading or look a word up**: in a book you are learning from, the
  first click in the text starts reading there, and a note says so. After that
  a click looks a word up, and ▶ in the margin beside any line reads from that
  line. On the phone the first tap does the same, and **Read from here** in a
  word's sheet now also plays when the book was paused. (#325)
- **A book gets a voice in its language later too**: a Dutch book added
  before a voice model that speaks Dutch was there stayed with an English
  voice. It moves to a Dutch one when the model is downloaded, or when you add
  the book to Language learning, unless you chose its voice yourself. The voice panel
  opens at a model that speaks the book's language. (#325)
- **Words are found in more of their forms**: clicking a word now finds what it
  is a form of in Turkish, Korean, Danish, Dutch, Norwegian, Swedish and Czech
  too, with the usual meaning first. (#325)
- **Small words mean what they usually mean**: Dutch *want* is "because" and no
  longer a cloth, Italian *alla* is "to the", Russian *лев* a lion. A pronoun's
  form, an Italian verb with a pronoun behind it (*raggiungerla*) and a Chinese
  word that is only another spelling now say what they mean, instead of naming
  the other word. German words keep their capital and ß in dictionaries
  downloaded from now on, and the capital decides between *essen* and *Essen*.
  Old Spanish spellings (*cojido*, *esclamó*) are found. (#325)
- A translated sentence of more than 600 letters is read out loud too, instead of turning the spoken translations off. (#325)
- **See how hard a Japanese word is**: in a book you are learning from, a
  coloured line under each word shows its JLPT level, N5 to N1, and names are
  coloured. The popup of a word says its level too. Switch it off with **JLPT
  level under words** in the reader's language menu. (#325)
- In a book you are learning from, only the word under the mouse lights up,
  not its whole sentence and the translation. A click on the right half of a
  Chinese or Japanese character no longer opens the next word. (#325)
- **A clicked word says what it means in that sentence**: the word of the
  translation that says it, with the right one of its meanings on top. Below
  that its form ("polite, past"), how else it is written, its kanji, and
  sentences with it. (#325)
- **The highlighted word keeps step better, in every language**: Kokoro now
  knows when it says each word in Spanish, French, Italian, Portuguese and Hindi
  too, where it was guessed from the length of the words. Kitten's word times
  come from the voice itself, and those of the other voice models are about
  three times as close. (#325)
- **Phone: ready for the Play Store**: Settings > About links to a privacy
  policy, and a Kotoba installed from the Play Store leaves updates to it.
  Starting a download no longer opens Android's battery question; when
  downloads may pause with the screen off, Downloads and Settings say so and
  take you to the setting. (#329)
- **Phone: the pairing code is read without Google's ML Kit**, which sends
  Google data on how it is used. An open-source reader (ZXing) does it now,
  on the phone itself. (#329)
- **Phone: Cancel works while pairing**: with the code still in front of the
  camera, pairing started again at once. A refused code no longer retries by
  itself either, so its message stays readable. (#329)
- **Phone: a voice you just installed is found right away**, also when the
  phone had voices for other languages only. It took a restart of the app.
  (#329)
- **Your own voices in the phone's voice list**: in the player and in
  Prepare on computer, your own mixes and voices come first, and only
  the ones in the book's language: the phone asks the computer for it when
  it doesn't know it yet. When the list holds several languages, each voice
  says which it speaks. Before, a book opened from a download listed every
  voice of every model, unlabelled, with your own at the very end. (#331)
- **Press and hold without the computer**: holding a book in the phone's
  Library while the computer is out of reach now says that selecting books
  needs the computer. Before, nothing was selected and the book opened, as
  if tapped. (#334)
- **Queue: one engine, one book being prepared**: the book open in the player
  no longer shows in the Queue as a second book prepared "at once" beside the
  one the queue is working on. Opening a book makes its next parts right
  away, and that read as "2 at once · 1 engine". (#335)
- **Dragging a cover no longer opens Uploads**: dragging a book's cover in the
  library and letting go switched to Uploads with an "only PDF, EPUB, …"
  error, because the cover image was taken for a dropped file. Only files
  dragged in from outside the app count as uploads now. (#336)
- **Select books by pressing on them**: press and hold a book in the library
  to start selecting with it, click the circle that shows on a cover when you
  point at it, or Shift-click a book. Ctrl-click still works. (#337)
- **A simpler selection bar**: it has Prepare, Add to collection and Mark as
  finished. Prepare next, the ⋯ button (which did nothing on a wide window),
  Done and the Select button at the top of the library are gone: unticking
  the last book or Escape ends selecting. Shift-click no longer highlights the
  page's text. (#337)
- **The Prepare dialog's voice list is the voice panel's**: a search box and a
  chip per language at the top, and the same voice rows, instead of one long
  list with a heading per language. (#338)
- **Voice models are managed where you choose a voice**: Settings no
  longer has a "Voice models" section. In the Prepare dialog (and in
  Settings' voice per language) each model in the list has one small
  action after Listen: download it (its size in the tooltip, progress and
  cancel right in the row), or delete a downloaded one with the trash
  button (it asks first, and won't delete a model that is in use). A model
  this computer can't run is shown dimmed with the reason. (#340)
- **No on/off for voice models**: a downloaded model can simply be used.
  Its engine starts by itself when something needs it (preparing a book,
  Listen, reading) and stops after 10 minutes without use, so it only
  takes memory while it works. Kokoro is always on. (#340)
- **Voice per language, in a smaller setting**: Settings > Voices no longer
  lists every language with an "Automatic" menu. Every language gets a
  fitting voice by itself; "Add language" (English too, and any language a
  voice model speaks) opens the same voice menu as the Prepare dialog to
  choose the voice, and a chosen language's button opens it again to change
  it or go back to automatic. A voice chosen on a voice model turns that
  model on and moves a new book in that language there. Choices made before
  are kept. (#341)
- **No more "Learn how many engines fit"**: the automatic engine count is
  decided from the video memory free at that moment, and Kotoba keeps no
  record of the pool sizes that fitted or of the video memory other apps
  used. What earlier versions recorded is deleted. (#342)
- **The phone has its own Library**: the Library on the phone is the books on
  the phone, the same whether the computer is in reach or not. Tap the
  computer's name at the top of the Library and its library slides down,
  with its search and collections and the books on the phone marked: "Send
  to phone" takes the text and the audio made so far (the phone voice reads
  the rest), "Prepare and send" has the computer make it first. What you get
  is followed in Downloads. Playing a book there puts it in the Library too.
  "Remove from this phone" never touches the computer's copy. Books
  downloaded or started before stay in the Library. The Library's first
  filter is a drop-down, Full audio (the books with all their audio on the
  phone, what it opens on), Partial audio or All books; the shelves filter
  within it, and a search looks through every book. Out of reach, the
  computer's name stays, with a hollow dot. (#344)
- **PDFs on the phone**: the phone reads the text of a PDF itself, without
  the running heads, footers and page numbers, with its lines and hyphenated
  words joined. A scanned PDF goes to the computer, which can read it. (#344)
- **The phone reconnects after being out of reach**: coming back to the
  computer's Wi-Fi, the phone could stay "searching" for good, its requests
  going out over connections that had died while it was away. It now uses
  the newest connection first and is back within seconds. (#345)
- **Pausing on the phone lets the computer get on with its queue**: a book
  played on the phone stayed first in the computer's preparation queue while
  it was paused, and for 15 minutes after the player closed. Now the phone
  stops asking for it when paused and tells the computer when it stops. (#346)
- **No loose commas and dashes where a citation was**: "the disease [3], [4]."
  is now read as "the disease." instead of "the disease , .". Books already in
  the library change when their text is read again. (#347)
- **Books are prepared too when Kotoba runs at a low priority** (for example
  started with `nice`); that failed before. (#348)
- **No error screen when another book takes the player's place**: when the
  computer started another book on the phone, or a bookmark opened the whole
  book over a chapters file, the screen of the book that was closed stayed
  behind and could show an error. It now goes away. (#349)
- **Chinese and Japanese books keep their own punctuation**: `，` and `？` no
  longer turn into `,` and `?`. Books already in the library change when
  their text is read again. (#350)
- **Fewer sentences cut in the middle**, most of all in Korean, German and
  Japanese: no more pause where a sentence goes on. (#351)
- **Deleting the book in the player** no longer tries to save its reading
  position afterwards, which gave an error in the console. (#352)
- **The highlight and clicks land on the right word after an emoji** on the
  desktop. They were off by a character for each emoji before it. (#353)
- **Add books straight into a collection**: after choosing files with **Add
  book… > Books to listen to** you see your
  books with their covers and titles, and can put them in a
  collection, or in a new one. **Add book…** has the same menu in Language
  learning now.
- **Test builds work again, and come out every night**: with **Show test
  builds** on (Settings > General > Updates > Advanced), Kotoba offers the
  newest build of what's coming next, with a list of what changed since the
  one before. The switch found nothing until now. If you also let Kotoba check
  by itself, it does so once a day instead of once a week, and earlier test
  builds are in the list of all versions, so you can go back to one.
- **A new version stays marked** on Settings until you install it, instead of
  only showing a notice that goes away. The notice's **What's new** now opens
  Settings at Updates.
- **What's new covers every version you missed**, not only the newest one, and
  **Skip this version** hides a version until the next one comes out.
- **Updates no longer pile up on your disk**: Kotoba deletes used installers,
  and keeps the five newest of the library backups it makes before an update,
  plus the last one from before you switched from a release to test builds.
  Backups you made yourself, and those from before a forced downgrade, stay.
- **Restart buttons bring Kotoba back** when it runs as an AppImage, after an
  update and after choosing another speech engine. They only closed it.
- **A crash or a full disk no longer wipes the app's own settings** (theme,
  speech engine, updates), and a damaged settings file no longer keeps Kotoba
  from starting.
- **A download that stalls, drops or doesn't fit on the disk says so**, and a
  failed update no longer leaves a library backup behind.
- **A book you add again is safe**: after its file and the book itself were thrown
  out, adding the book again could make the next library sync delete it for good.
  Tidying the library folder could do the same to a book's reading position. (#356)
- **Backups work while a book is being translated**, also of a big library or to a
  slow disk. (#357)
- Updates: choosing a version that was downloaded already no longer hangs on the
  backup. (#358)
- Tidying the library folder from Settings says which books couldn't be renamed,
  instead of closing. (#359)
- Markdown files with a page break inside a paragraph can be added. (#360)
- Typing Japanese, Chinese or Korean in a search field: Enter, the arrows and Escape
  work on the word being typed, instead of already opening a result or closing the
  search.
- Searching for か no longer finds が, nor 가 the word 각하.
- Shortcuts work with Caps Lock on (B hid the sidebar instead of adding a bookmark),
  and holding Space down no longer starts and stops the book over and over.
- A book added last night says "yesterday" this morning, not "today".
- Stats: switching quickly between the last 7 and 30 days always shows the chosen one.
- Phone, language learning: a translation that was still being made when the phone
  saved it is completed the next time your computer is in reach, also in the open
  book. Offline it stayed as short as it was.
- Phone: with a new dictionary, words are found the right way at once, not only after
  opening the book again; and the word no longer stays without a meaning when the
  dictionary arrives just as you tap.
- Phone: tapping a long sentence in Saved words reads all of it, not only the word.
- Phone: a book whose place is in a part you skip now (a footnote, a table) goes on
  right after it, instead of starting from the beginning.
- Phone: books you finished on the computer no longer stay in Continue.
- Phone: "yesterday" is yesterday, no longer up to two days ago.
- Phone: getting the dictionary for a Norwegian book shows how far it is.
- Phone: a book removed while the last of its file came in stays removed.
- Phone: a book with a very long title can be saved as an audiobook file.
- Phone: a place in skipped notes at the very end opens the last part, not the
  beginning.
- Phone: the lock screen shows a book's real length while its audio is still being
  made, and downloaded files show the newest translation offline.
- Prepare: the time it takes no longer depends on how fast you play the book: at 2×
  it said half of what it really takes. On the phone too.
- Phone: a change made while the Library is being read shows at once, not only after
  the next one.
- **PDFs in Japanese and Chinese**: no more spaces in the middle of a word where a line
  ends, and a paragraph that goes on over the page is one paragraph. Extract the text of
  a book again to get this for one you have already.
- Phone, PDFs read on the phone: paragraphs are kept apart when a page has several (a
  novel often became a few enormous ones), Japanese PDFs made by Chrome have the right
  characters, and words are no longer split or glued in PDFs that use standard fonts.
  Remove a book and add it again to get this.
- Phone, Settings: "Saved words" shows as soon as you have a first language book, and a
  paused or partly sent book is no longer counted as downloading.
- Phone: the "Downloading…" notification goes away also when the download was over before
  you answered whether Kotoba may send notifications.
- Phone: files with a long Japanese, Chinese or Russian name can be shared with Kotoba
  and sent to your computer.
- Phone: notifications have Kotoba's book as their icon instead of a white shape, and the
  lock screen shows the cover of books added on the phone itself.
- Phone: no more empty floating window after the app was started anew.
- **The end of a book**: on the computer, playback reaches it. It hung on "Buffering" a
  tenth of a second before the end of nearly every book, which then never counted as
  finished. Play starts a finished book again.
- Player: clicking a sentence in a part that is skipped (a footnote, say) plays it and
  goes on after it, where it could hang. The next and previous sentence buttons pass
  skipped parts, and the chapter buttons pass chapters with only a picture.
- Player: a part that couldn't be made is tried again when you pause and press Play.
- Very short lines ("Yes.", a page number) are no longer made three times and marked as
  poor audio.
- Chinese text with a small or circled digit (m², ①) can be read out loud by Kokoro.
- Audiobook files: a long book no longer fills the memory of Linux computers while it is
  made, chapters without any audio are left out, deleting one that is being made stops
  it, and you can make it again after your phone has taken the file.
- **E-books with a chapter's number and title in two headings** ("I", then
  "Marseille") get one chapter, "I. Marseille", instead of an empty chapter for every
  number. Extract the text of a book again to get this for one you have already. (#355)
- Phone: opening or downloading a long book takes much less data: its text comes over
  compressed and its parts only once (*War and Peace*: about 5 MB instead of 41). Needs
  this version on the phone and the computer. (#354)
- AMD graphics cards on Linux: without the C++ compiler's files no voice ever loaded.
  Kotoba now says so when it starts, with the command that installs them, or runs on the
  CPU if you prefer. (#363)
- **Some e-books lost their paragraphs and chapter titles**: when a book wraps
  its text in `<article>` or `<main>`, everything in it became one paragraph
  with the words glued together. The page numbers of the printed book no longer
  end up inside words ("sen12tence"), hidden text is left out, and a glossary's
  terms are apart from their meanings. Extract a book's text again to fix it.
- **Initials in Spanish and French names stay initials**: "Franklin D.
  Roosevelt" was read as "Franklin don Roosevelt" and "J. M. Coetzee" as
  "J. Monsieur Coetzee".
- **Putting the old names back in the library folder** can be tried again when
  a network folder drops out halfway. The old names were forgotten before.
- **The Library's sort and group list looks like the rest of Kotoba**: it opens
  as one of the app's own menus, with a check beside the choice in use,
  instead of the plain list of the browser. The choices are the same.
- **Fractions and powers in books**: "2½ cups" became "21⁄2 cups" and was read
  as "twenty-one two", and 10⁶ became 106. They stay as they are and are read
  "two and a half" and "ten to the power of six", "2 1/2" too. A book you have
  already is read right at once; extract its text again to see it right.
- **English numbers are read right in more places**: £, € and ¥, "$5M" and
  "$2bn", a minus ("-5°C" was read as five degrees), ".5", dates such as
  2020-01-15, versions such as 2.0.1, and "Main St." as a street. "At 5:30
  Amy left" is no longer "five thirty a m y".
- The raised number of a footnote is no longer read out loud in e-books and
  text files that don't mark it as one.
- **Abbreviations and units are read as words** in English: "Lt. Dan" was
  "L T Dan" and "6 ft. tall" "six F T tall". Also Capt., Gen., Rev., Mt., Fig.,
  pp., vol., Jan., kg, cm, mm, km/h, m², 5'10", #5 and WWII. Phone numbers and
  ISBNs are read digit by digit instead of as thousands.
- **Spanish, French, Italian and Portuguese numbers and titles**: "1.234" was
  read as "one, two hundred thirty-four", "M. Dupont" as "em Dupont", "XIXe" as
  noise and "2½" half in English. These, "3,50", -5, R$ 5,00, "Sr.", "Sig.",
  "n.º 5" and more are read right now, and "1.º" no longer turns into "1.o" in
  the text.
- **Phone: faster downloads**: the phone waited for its storage after every
  few seconds of audio, which could hold a download far below the speed of
  the Wi-Fi. It now saves many pieces at once.
- **Phone: the text comes first**: a book you send to the phone gets its text
  before its audio, without waiting for the texts of your other books, so you
  can read along from the first piece. Text that didn't arrive is fetched
  again later.
- **Phone: downloads go on after the connection drops**: they pick up as soon
  as the computer is back, and audio files continue where they stopped
  instead of failing. A busy transfer is no longer taken for a lost computer.
- **Phone: adding a book is more reliable**: a book is no longer refused
  because Kotoba is still starting on the computer, a file that is gone from
  the phone says so instead of breaking the connection over and over, and a
  different book with the same file name is no longer skipped on a retry.
- **Move to All books**: a book under Uploads can be put in your library folder
  with your other books, from its ⋯ menu or for several selected at once.
- **Kotoba** at the top of the sidebar has a logo, and clicking it goes to All books.
- **When Kotoba crashes**, the screen says so in plain words, with a button to copy
  the error and details you can read.
- A damaged link to a book opens the library instead of crashing Kotoba.
- Searching Uploads without a match says so, instead of "No documents yet".
- **Keep the library folder tidy**: a new switch in Settings > Storage, off by
  default. Turned on, Kotoba names the books in your library folder
  after their title (`Steve Jobs.epub`), instead of the long names downloads
  come with. You see every new name first and nothing is renamed until you
  agree. Books stay in the folder they are in, KOReader's `.sdr` folders and
  other formats of a book are renamed along with it, and books managed by
  Calibre are left alone. **Put the old
  names back** undoes all of it.
- **Open folder** in Settings > Library opens your library folder in the file
  manager.
- **A book being translated** shows how many sentences are done and about how long
  it still takes, on its card and in its Translation window. Translating is also faster on most computers.

## 1.0.0 (2026-12-22)

- **An older Kotoba no longer runs on a newer library**: opening a library
  that a newer version of Kotoba has already upgraded now stops with "This
  library is from a newer Kotoba", instead of quietly using it and risking
  lost progress or bookmarks. Install the newer version again to keep using
  it. (#317)
- **Install the new version from inside the app**: on the AppImage and on
  Windows, Settings > Updates has an Install button for a new release. Kotoba
  downloads it from GitHub, checks it against the release's list of files and
  their SHA-256, and puts it in place; "Restart to update" starts it, "Later"
  leaves it for the next start (Windows: installs it when you quit). Nothing
  downloads without the click. The .deb, .pacman, tar.gz and AUR installs keep
  the link to the release. (#319)
- **Install any version, an older one too**: on the AppImage and on Windows,
  Settings > Updates > All versions lists every release from 1.0 on with its
  notes. Each installs with a click, after a backup of your library (in
  Documents › Kotoba backups). A version that uses an older library format can
  only be forced: Kotoba says what may break and asks you to type the version
  number first. (#320)
- **Test builds, for those who want them**: Settings > Updates has a
  collapsed Advanced part with a **Show test builds** switch, off by default.
  Turned on (after a warning), checking for updates also offers the newest
  test build, marked as one, and it installs like a release. Turning it off
  only hides test builds again. A test build says so in Settings > Updates.
  (#321)
- **Desktop: stop timer lengths in minutes, and volume in a narrow window**:
  the stop timer now lists 60, 90 and 120 minutes instead of "1 hr",
  "1½ hr" and "2 hr", so every length is in minutes. When the window is
  too narrow for the volume slider in the player bar, hovering the speaker
  opens a vertical slider above it: drag up for louder. (#306)
- **"Back to current" stands out and points the way**: the reader's floating
  button is now filled like the play button, so it reads as a control over
  the page text, and its arrow shows whether the sentence being read is
  above or below (or in an earlier or later chapter). It rises in and
  leaves more smoothly, and stays still with reduced motion. (#311)
- **The player bar's bookmark button removes a bookmark too**: on a sentence
  that has a bookmark the button is filled, and pressing it (or `B`) removes
  the bookmark. Before, it only added one and did nothing on a bookmarked
  sentence. (#313)
- **Zonos 3 reads every language in that language**: Czech, Danish,
  Dutch, Finnish, Norwegian, Polish, Romanian, Russian, Swedish, Turkish and
  Ukrainian were read with the English voices, which Zonos reads as an
  English speaker would, often past understanding. Each now has a woman's
  and a man's voice of its own. A book that used an English voice reads on
  in the new voice of the same gender; parts already made keep the old
  sound until the book is made again.
- **Desktop: a tidier player bar**: the controls on the right are in three
  groups (speed, voice and stop timer; device and volume; then More, last),
  and the bookmark button moved next to the book's title. A running stop
  timer no longer puts its time on the button, which pushed the rest of the
  bar aside: the stopwatch lights up and a ring around it empties instead,
  with the exact time in its tooltip.
- **Phone player controls say what they are**: the arrow under the player
  is "More"/"Less", the three ways to save the book as a file are one
  "Save as audio file…" entry with a sheet, the Chapters and Sleep sheets
  have titles (Sleep says what the running timer does) and the last chapter
  is no longer under the navigation bar. The sheet for playback on your
  computer has the cover, the same speed control as the phone's player and
  "Stop on <computer>". (#293)
- **Phone Settings in one line each**: every option explains itself in one
  short line (the update check took four); what the update check asks
  GitHub now sits under About › Privacy. "Re-extract text" says what it does,
  the Prepare sheet lists the book's own voice first, and the text settings
  call line spacing "Spacing" so it fits beside its choices like the rest.
  (#295)
- **Phone: a book opens at once**: tapping a book in the Library shows the
  player straight away, loading, instead of nothing for seconds on a slow
  connection. When the phone voice stood in only because the computer was
  slow to answer, the player goes back to the prepared audio by itself as
  long as nothing has been heard yet. The voice sheet shows the computer's
  voice that is playing under "Playing now", Android's voices are named by
  their region ("United Kingdom 2" instead of "Phone voice 2"), and the
  times read "≈" while the phone voice reads, since they are worked out from
  the text. (#292)
- **Phone Library and Downloads tidied**: book cards say "8% read" like the
  Continue row; shelves with no books ("Prepared 0") are hidden; the
  computer's name leaves the bar when the title folds, so it no longer cuts
  the title to "Lib…"; the selection ring shows on white covers; Downloads
  lists a book's chapter files under the book ("Chapters 2-3") instead of as
  more rows with the same title, and its empty page points to ⋯ and Prepare.
  (#294)
- **No more upload list on the phone**: a file added on the phone shows as a
  book in the Library while it is on its way to your computer, with what is
  happening on its card ("Sending… 40%", "Waits for your computer",
  "Couldn't send"). Tap it to try again, read an EPUB on the phone, or not
  send it. Sent files are no longer listed: the computer's book takes their
  place. The "Sending to your computer" card and its "Clear done" are gone.
  (#286)
- **Reader header stays one row in a narrow window**: "Read & Listen" shortens
  to "Read" and a PDF's Text / Pages switch folds into one button, so the
  book text no longer moves down. (#287)
- **Right-click a book in the library** to open its menu, the same one as the
  "⋯" button. (#287)
- **Smaller fixes**: no more "NaN" warning while a book opens; the reader's
  audio button says what it does; the player's "⋯" menu lists Voice only when
  the bar has no Voice button of its own; Settings › Performance asks for the
  video memory to keep free in GB, like its meter; the Storage page's "books
  not prepared" sits with the total; Listening stats with nothing listened
  shows only the message; the library grid fills the row in a narrower
  window. (#287)
- **Desktop: the sleep timer is now a stop timer**: a stopwatch button,
  "Stop playing after", with "End of chapter" first and then 15, 30 or 45
  minutes, 1, 1½ or 2 hours. Using the app near the end no longer starts the
  timer over; "Cancel timer" stops it. The phone keeps its sleep timer.
- **No more blank book titles on the phone**: a title made only of
  invisible characters (zero-width spaces and the like) now counts as no
  title, so the phone shows the file name, or "Untitled", instead. (#275)
- **A damaged pairing link says so plainly**: pasting or scanning a pairing
  link that was cut off or changed on the way showed an error like
  "Unfinished UTF-8 octet sequence". The phone now says the link is
  damaged and to copy it again from Kotoba's Phone panel or scan the code.
  (#273)
- **Phone library search ignores accents**: searching "cafe" now finds
  "Café", and "emile" finds Émile Zola, in the title, file name, author
  and series. It works the other way round too. (#276)
- **Books still being prepared come last in the phone's author and series
  sections**: sorted by author or series, a book the computer is still
  preparing stays under its author or series, after the books there that are
  ready, as it already came last in the other sorts. (#277)
- **Read-along on the phone lines up after an emoji**: the highlighted word,
  the sentences and the italics no longer move one character further along
  for every emoji before them. (#272)
- **Names with invisible characters and impossible listening times are
  turned away**: a collection, book title, author, series, bookmark note
  or voice name holding a control character (such as NUL) was saved and
  then shown blank. It is now refused with a clear error; tabs and line
  breaks still work. A listening session that ends before it starts, or
  is dated before 2000 or in the future (year 9999), is refused too
  instead of being counted in the stats. (#270)
- **The library search ignores accents**: searching the library for "cafe"
  now finds "Café", and "strasse" finds "Straße", in a book's title, author
  or series, as the search inside a book and the phone's library already
  do. The search inside a book now also treats ß, æ, œ, ø, ł, đ and ı as
  ss, ae, oe, o, l, d and i, like the phone. (#283)
- **The phone splits German, Arabic and French sentences like the computer
  does**: in a book read in on the phone, "z. B.", "d. h." and "u. a." no
  longer end a sentence, a sentence ends at the Arabic question mark (؟),
  and a French closing guillemet (« … ») stays with its sentence instead of
  starting the next one. Books already on the phone keep their sentences.
  (#274)
- **A book trashed on the phone leaves the desktop too**: the library drops
  its card at once, a restore brings it back, and if it was the book playing,
  it stops with "moved to the Trash on another device". Opening a book that
  is gone says so in plain words. (#264)
- **Moving a book to the Trash stops its export**: an export that was still
  running kept the engine preparing the whole book while it sat in the Trash,
  and an export interrupted by a shutdown started again on the next start.
  Both are now cancelled when the book is trashed; finished exports stay.
  (#265)
- **Broken text and impossible positions are turned away with a clear
  error**: a request holding a lone surrogate (half of a UTF-16 character)
  in any text field gave a 500 Internal Server Error and saved nothing. It
  is now a 422 that says what is wrong. A reading position, bookmark or
  now-playing offset that isn't a number from zero up (NaN, Infinity or
  below zero) is now refused too. Before, a NaN gave a 500, and an
  Infinity was saved and read back as null. (#262)
- **A phone that drops off shows as disconnected within about a minute**: when
  a phone's Wi-Fi went off while Kotoba was open on it, the computer kept
  showing it as connected (and what it was playing) for about 15 minutes.
  It now drops a phone that has sent nothing and taken nothing for a
  minute. A phone that is just quiet, or busy downloading a book, stays
  connected. (#257)
- **A data folder Kotoba can't write to is said so**: when it is read-only
  (a read-only disk, or one Linux made read-only after an error) or belongs
  to another user, the start screen says "Kotoba can't write to its data
  folder" with what to check, instead of starting as if all were well. If it
  happens while Kotoba runs, the player and the Queue page say so, and a
  setting or an upload gives the same text instead of "Internal Server
  Error". Preparing waits instead of retrying hundreds of times a second,
  and a failure that repeats is logged once a minute. (#244)
- **The logs stay small**: past 20 MB, `api.log` (and each engine's log)
  starts again, keeping the output before it in `api.log.1`. (#244)
- **The phone's Continue card follows the computer**: when the place in a
  book moves on the computer, the phone's Library shows it within seconds
  while connected. It kept the old place until a pull to refresh. (#246)
- **A library folder on a network share that stops answering no longer
  freezes Kotoba**: everything Kotoba does in the folder now has a time limit.
  When the share hangs (Wi-Fi gone, NAS asleep) or has dropped, Rescan says
  "The library folder … isn't answering (network share?)" instead of hanging
  or showing "Internal Server Error". The rest of Kotoba keeps working, it
  starts without waiting for the folder, and the library page says the folder
  isn't answering. Kotoba syncs it again as soon as it answers. (#251)
- **"Setup couldn't finish" says why**: when setting up the speech engine's
  runtime fails, the screen now names the cause when it can tell, with what
  to do: "No internet connection" (Retry when you're back online), "The disk
  is full" (how much space setup needs, and where), a secure connection that
  couldn't be made, or a folder Kotoba can't write to. The technical details
  stay under "Show details", with the error first instead of after the list
  of downloads. (#253)
- **A full disk is said so**: when the disk with Kotoba's data folder is
  full, the player and the Queue page say "The disk is full: free some
  space for Kotoba to go on preparing audio", with the space that is free,
  and preparing goes on by itself once there is room. An upload to a full
  disk says the same instead of "Internal Server Error". A full disk no
  longer makes the voice engine wait as if it were broken. (#243)
- **Setup checks for free space before downloading**: setting up the speech
  engine's runtime (about 9 GB for an AMD graphics card) now first checks
  that the disk has room for it, and stops right away if it doesn't, instead
  of downloading for minutes and then failing. (#253)
- **The phone asks again about the computer's newer place when a book is
  opened again**: closing the player keeps the book loaded in the mini player,
  and opening it from Continue then went on at the phone's place without the
  "Your phone and computer stopped at different places" question, even after
  listening on the computer. It now checks the computer's place again, and
  asks when the computer was used after the phone and the two are more than
  30 s apart. (#215)
- **Automatic engines stay within the computer's memory**: each engine on
  the graphics card also needs about 1.5 GB of RAM, so with a big graphics
  card on a 16 GB computer the automatic "Engines per book" could use up the
  RAM. It now adds an engine only while RAM has room for it, and gives one
  back when memory runs low, down to one engine. Settings > Performance
  says when RAM is the limit, and warns when a number you set won't fit.
  (#247)
- **A deleted export no longer gets stuck on its way to the phone**: deleting
  an export, or its book, after "Send to phone" takes it back from every
  phone's inbox. A phone asking for an export that is gone is told so
  ("export deleted") and lets it go, instead of trying again for as long as
  it is connected. (#241)
- **Desktop: "Video memory to keep free" can't be more than the graphics card
  has**: Settings refuses it, and says so beside the field if an earlier one
  is. When that setting is what leaves too little room, the "Synthesis
  paused" notice now names it instead of blaming other apps. (#232)
- **Changing a playing book's language no longer stops all audio**: the parts
  spoken differently in the new language (numbers, abbreviations) were made
  again and again from the old text, so playback stopped at the first of them
  and no other book got audio until Kotoba was restarted. They are now made
  once, from the new text. (#226)
- **Phone: at the end of a book or file the player shows play**: it kept
  showing pause, and Android kept the media notification on "playing", so it
  couldn't be swiped away. (#214)
- **Drop or choose many books at once**: every file dropped on Uploads, or
  chosen in its file picker, is read in, one after another, with a summary
  ("Added 48 books. 2 files couldn't be read: …"). Only the first was read
  before. Books dropped anywhere else in the window are read in too; that did
  nothing before. (#219)
- **Renaming or moving a book in your library folder keeps it as it was**: its
  place, bookmarks, stats and prepared audio stay, and it isn't added a second
  time. A rescan finds it again by its content. (#222)
- **A book with the wrong file extension is read anyway**: an EPUB named
  `.pdf` (or any of PDF, EPUB, MOBI and Word under another one) is read as
  what it is, from an upload or the library folder. A PDF that still can't be
  read says so in words instead of "PDFium: Data format error". (#204)
- **A restored library is ready at once**: backups now keep the text of every
  finished book, so after a restore the books open where you left them instead
  of being read again, which took about half an hour of a busy computer for 60
  books. A backup made with an older Kotoba still restores; its books are read
  again, and the restore dialog says so. Books are also read in about a tenth
  faster. (#207)
- **Phone: a finished file no longer overrides the computer's place**: a
  player left at the end of a file kept saving and sending its place, so a
  place moved on the computer after that was undone within a minute, and the
  phone opened the book at its own place without asking. The phone now saves
  and sends a place only when it has changed. (#215)
- **A voice that part of a book uses can't be deleted**: a blend or other voice
  of your own given to a stretch of a book (“Give these parts another
  voice”) could be deleted, and the book then showed a raw error. Deleting
  it is now refused until those parts get another voice, and a part that
  can't be made says why in plain words. (#216)
- **The voice picker says "GPU" or "CPU"**: an engine on an AMD graphics card
  was shown as running on "cuda". (#218)
- **Api: blend weights that aren't sane numbers are refused**: weights so large
  that they add up past the float limit saved a blend of 0% and 0%, and NaN or
  Infinity gave a 500. Both now get a clear error. (#217, #202)
- **Backups keep which parts of a book are in which voice**: after a restore,
  a book whose earlier parts kept their old voice is shown and played as it
  was, instead of as one voice. (#198)
- **A book in your library folder that Kotoba can't read no longer stops a
  backup**: it is left out, and the backup names it when it is done. A file
  Kotoba can't read is no longer reported as "isn't allowed to write the
  backup there". (#199)
- **Backups with your library folder are about half the size**: each book was
  stored twice. Backups made before this still restore; an older Kotoba asks
  to be updated to restore a new one. (#200)
- **Settings changed elsewhere show up at once**: a setting saved in another
  window, from the phone or by an api client, such as the library folder, now
  shows in an open window without reloading it. (#205)
- **Api: bad settings get a clear answer**: a number that isn't finite (NaN,
  Infinity) gets a 422 and a NUL character in the library folder path a 400
  with a message. Both used to give a 500. (#202, #203)
- **Desktop: switching "Speech engine runs on" back downloads nothing**: the
  runtime of the device you switched away from (several GB for a GPU) is kept,
  so switching back to it starts at once. Only the last one is kept. (#201)
- **Phone: the play and pause keys of a headset, car or watch** now only play
  and only pause. Both used to switch between playing and pausing, so a car
  that sends "pause" as it disconnects could start the book. The play/pause
  key and a headset's single button still switch. (#192)
- **Change voice without redoing the book**: the parts you've already heard keep
  the voice you heard them in, and only the rest is made in the new one. The
  Voice panel shows which voice reads which stretch, where you can also give a
  stretch another voice, or use one voice for the whole book again. An export
  asks whether you want it as you hear it or in one voice. This works between
  voices of the same voice model; another model still reads the whole book. To
  always have one voice, turn off **Settings > Voices > Keep earlier parts when
  changing voice**. (#161)
- **Storage page: voices and unused audio**: a book in several voices shows how
  much of it is in each, and **Delete unused** removes audio in voices the book
  doesn't play any more. (#161)
- **All voices are equally loud**, in books, exports and voice samples. (#161)
- **Phone: a book you open with Kotoba is no longer lost** when Android closes
  the app in its first seconds: it is added the next time the app starts.
  (#190)
- **Phone: a very long book title no longer fills the screen** in the "Added"
  message; it is cut short. (#189)
- **Phone: start without a computer**: the app no longer has to be paired first.
  Its first screen also offers **Add a book**: choose an EPUB and Android's own
  voice reads it. Pair whenever you like, also later, from Settings; the books
  on the phone and your place in them stay. (#106)
- **Phone: read an EPUB without your computer**: when the computer is out of
  reach, an EPUB you open or pick on the phone has a **Read on this phone**
  button in the Library. The phone takes out the text itself and reads it with
  the phone voice, with chapters, pictures and bookmarks. The file still goes to
  your computer later. Books with copy protection can't be read. (#106)
- **Phone: save only some chapters**: in the player's menu, **Save some
  chapters** makes one M4B or MP3 of the chapters you pick, such as the next few
  for a train ride. Your computer only has to make those. The file has its own
  line in Downloads that says which chapters it has, and it never replaces the
  whole book. Needs this version of Kotoba on your computer too. (#104)
- **Phone: open a book with Kotoba**: Kotoba is in the "Open with" list of file
  managers, browsers and other apps. The file is kept on the phone and goes to
  your computer when it's in reach, also if that is days later. A file the
  computer already has isn't added twice, and a message says what happened, or
  why a file can't be read. (#101)
- **Phone: send Word, text and Markdown files** too, the same types as the
  desktop. If Kotoba on your computer is too old for them they wait on the phone
  until you update it. (#101)
- **Phone: hear about a new version**: Settings > Updates has a **Check now**
  button and, off by default, **Check once a week**. A new version shows a link
  to its download page; a dot on Settings tells you the weekly check found one.
  Only GitHub is asked, and nothing about you or your books is sent. Settings
  also says so when the phone and the computer have different versions, and
  which of the two is older; that needs no internet. (#102)
- **Make a voice by describing it** (VoxCPM2): choose **Describe a voice** in the
  Voice panel and say what it should sound like, such as "an older man, gravelly
  and slow, slightly amused". Every try is a different voice; save the one you
  like and it reads the whole book.
- **Clone a voice** (VoxCPM2 and Zonos 3): choose a recording of 10 to 20 seconds
  of somebody speaking and Kotoba reads with that voice. The recording stays on
  your computer. Only use a voice you have permission to copy.
- **Change the pace** (Zonos 3): have a voice itself speak slower or faster, from
  very slow to fast, apart from the playback speed. For languages in Latin script.
- **Listen before you save**: every voice you make can be heard first, with
  **Listen** next to the save button. The model already loads while you pick
  voices for a blend.
- **Kitten TTS voices can be blended** too, also across languages.
- **My voices**: the voices you made yourself are together in the Voice panel.
- **Backups include the voices you made**: blends, described and cloned voices,
  and voices at another pace. Restoring adds them to the ones you already have.
- **Computers with two graphics chips**: Kotoba could measure the memory of the
  small built-in one, and then said "waiting for VRAM" and stopped reading.
- **Closing Kotoba while it reads books in** (after adding many, or restoring a
  backup) no longer marks the ones it was busy with as damaged.
- **Deleting a voice you made asks first.**
- **VoxCPM2 no longer skips text in brackets.** It took "(quietly)" for an
  instruction and left it out. Audio made before this keeps the gaps until it is
  made again.
- **Phone: reading settings**: the new **Aa** button above the text you read
  along with sets the text size (on top of Android's own), line spacing, a serif
  font and how the spoken sentence and word are highlighted: on or off, and how
  strongly. You can also choose a light or dark theme for the whole app there, or
  in Settings > Appearance. Changes show at once, work offline and stay on this
  phone. In long paragraphs the text now keeps up with the line being read. (#100)
- **Phone: choose the voice in the player**: the top of the player shows which
  voice reads the book; tap it for the list. First what works right away, also
  without your computer: the voice you downloaded and the phone's own voices.
  The computer's other voices are below that. Choose one while the computer is
  away and the phone asks for it as soon as it is back; until then you can
  cancel. The audio you have keeps playing until the new voice is complete on
  the phone, and switching goes on at the same sentence. Star the voices you
  like to keep them on top. Samples you have played also play offline. (#99)
- **Phone: listen to any book without your computer**: the new **Phone voice**
  reads a book with Android's own voice when there is no prepared audio, so a
  book nobody prepared, or the rest of a half-downloaded one, plays on a train
  or with the computer off. It sounds plainer, but starts within seconds. The
  player says when it is used and offers to switch back once there is prepared
  audio. For this the phone keeps the text of every book in your library, after
  connecting once. Choose when to use it, and which voice, in Settings >
  Listening. Only voices that work offline are offered, so your books stay on
  your own devices. Works with Google's and Samsung's speech engines. (#97,
  #180)
- **Phone: italics and bold while you read along**, as on the desktop, also
  offline. For EPUB and MOBI books. Books already on the phone get them the next
  time it is connected, without downloading the audio again; for a book added
  before the desktop kept italics, choose **Re-extract text** there first. (#105)
- **Phone: changing a voice no longer costs you the downloaded book**: when a
  book gets another voice on the computer, the phone used to delete its saved
  audio before the new voice was there. Now the voice you have stays and keeps
  playing, also offline, until the new one is complete on the phone. The book
  takes extra space until then. (#99)
- **Audio you made by listening stays until you delete it**: it is no longer
  removed after a number of days, so "Remove unused audio after" and "Keep audio
  made while listening" are gone from Settings > Storage. See what takes space,
  and delete it, under **Storage**. Books in Stream mode still keep nothing, and
  an audiobook the phone has downloaded is always removed from the computer.
- **All Kokoro voices are there from the start**: no more downloading them one
  by one. They are fetched in the background with the voice model (about 21 MB
  in all), so they also work offline afterwards. The play button that lets you
  hear a voice is easier to spot.
- **Blend voices where you pick them**: choose **Blend voices** in the Voice
  panel, tick two to four voices, set how much of each, listen to it and use the
  result. Give it a name: that is what you see while listening. The separate
  "Manage voices" window is gone; delete a blend with the bin icon next to it.
- **A calmer library while books are added**: covers, titles and authors now
  appear first, before the slower reading of the text, so a big library looks
  complete early on. Books that aren't ready look like any other and stay where
  they are; one line above them says how many are ready. Long file names with
  an author, year and publisher in them are shortened to the title. Open a book
  that isn't ready and it is read right away, without waiting for the others:
  its first chapters are there within seconds, the rest follows by itself.
- **Settings, tidied up**: everything now sits where you'd look for it, under
  Listening (Voices, Playback, Text to skip), Books (Library, Storage, Backup)
  and App (General, Performance, Listening stats). The default voice is with
  the voices, all the skip switches are in one place, and the theme and updates
  are under General. Changes are saved as you make them, so the Save button is
  gone, and a change that can't be saved says why next to the setting. It looks
  calmer too, in light and dark. The keyboard works properly in it: the arrow
  keys move between categories, Tab stays inside, and Escape in the voice
  picker no longer closes Settings as well.
- **Windows: updating while Kotoba is open works.** Parts of the old version could
  stay behind and block the new one's setup ("Setup couldn't finish") until
  Windows was restarted. Kotoba now clears them away, and no longer leaves
  any behind. (#119)
- **Windows: voices in other languages work on every PC.** Without Microsoft's
  C++ runtime, which many programs install but a new PC lacks, Spanish, French,
  Hindi, Italian and Portuguese voices failed, and unusual English words such as
  names were skipped. Kotoba now brings what it needs. (#119)
- **Starting Kotoba from a terminal** or another program that closes later no
  longer ends in a "JavaScript error" when Kotoba quits or restarts. (#119)
- **A clearer start-up screen**: when a program Kotoba needs is missing, it says
  which one and what it's for, and continues by itself once you've installed it.
  Other start-up errors explain themselves without opening "Show details". The
  screen now looks like the rest of the app, in light and dark.
- **A new install asks where your books are**: pick the folder and they show up
  in your library right away. You can change it later in Settings.
- **Back up and restore**: Settings > Backup in the desktop app saves your
  library in one file: books, reading positions, bookmarks, collections,
  listening stats and settings, and if you want the prepared audio and the files
  in your library folder. Restore it later or on another computer, also under
  another user name. Your current library is only replaced once the backup has
  been unpacked and checked. The file holds your original books, not what Kotoba
  makes from them, so it stays small; after a restore the books are read again.
  Phones have to be paired again on a new computer.
  (#136)
- **A much smaller install on computers without a supported GPU**, Windows
  included: about 0.6 GB instead of 2 GB. Kokoro no longer needs PyTorch there,
  so Kotoba leaves it out. The other voice models do need it: the first time you
  turn one on in Settings, Kotoba installs what it needs (about 380 MB to
  download, 1.4 GB on disk) and shows how far it is. The first start after this
  update sets Kotoba up again, which needs internet, and then deletes the old
  files. Your books, audio and settings stay. (#108)
- **Less memory for the voice on computers without a supported GPU**: Kokoro
  now runs on ONNX Runtime there instead of PyTorch. The speech engine uses
  about 0.7 GB instead of 1.9 GB and is a little faster. Voices and word
  highlighting are the same, and audio you already have is kept. The first
  playback after the update downloads the voice model once more (325 MB). (#108)
- **Text, Markdown and Word files**: `.txt`, `.md` and `.docx` can be dropped on
  the window, opened from the file manager or put in the library folder.
  Headings become chapters; a text file's cut-off lines become paragraphs again;
  tables, captions and footnotes of a Word file follow the skip switches. Code
  blocks in Markdown are shown but not read. Old `.doc` files are not supported.
  Such files already in your library folder are added at the next scan. (#89)
- **See the original pages of a PDF while you listen**: PDFs have a **Text /
  Pages** switch in the reader. Pages shows the book as it was printed, with
  its figures, tables and equations, highlights the sentence being read and
  scrolls along. Click a sentence to listen from there, or right-click it to
  bookmark it. Zoom with the buttons or Ctrl + scroll. The choice is
  remembered per book. PDFs you already have show their pages right away; to
  get the highlighting too, choose **Re-extract text** in the book's menu.
  (#86, #87, #88)
- **Italics and bold** in EPUB and MOBI books are shown in the reader: stressed
  words, book titles, thoughts. What is read aloud doesn't change. Books you
  already have show them after **Re-extract text**; their audio is kept. (#85)
- **Reading settings**: the new **Aa** button in an open book sets the font
  (serif, sans, or OpenDyslexic, made for readers with dyslexia), the text size
  (80 to 200 %), the line spacing and the width of the text, for all books. The
  highlight can be made subtler or stronger there too, or turned off for the
  sentence, the word or both. Reset brings back the normal look. (#82)
- **Light or dark, whatever the system does**: Settings > General in the
  desktop app has System, Light and Dark. The start screen follows it too. (#82)
- **MOBI books**: `.mobi` files can be added like PDFs and EPUBs, from the
  computer, the library folder or the phone, with their chapters, cover,
  author and pictures. Books with copy protection (DRM) can't be opened. In
  the library folder, a MOBI next to an EPUB of the same name is skipped, so a
  Calibre folder doesn't give you the book twice. (#55)
- **The phone's Library does what the computer's does**: each book has a
  "⋯" menu with Mark as finished (handy when the last part of a book is
  credits or an index), Prepare, Prepare next and Remove from queue, Add to
  collection, Edit details, Re-extract text and Delete (to the computer's
  Trash). Several selected books can be prepared (with switches to download them
  to the phone and to put them first in the queue), added to a collection or
  marked as finished at once; More holds marking them unfinished, removing them
  from the queue, re-extracting their text and deleting them. Collections can be made, renamed and removed
  from the phone, there is a **Prepared** shelf, and the cards say when a book
  is up next or being prepared. The player's ⋮ menu has Mark as finished too.
- **Playback no longer stops** when you switch to another book right after
  changing the speed or another setting of the first one (#57).
- **A file that cannot be deleted** (open in another program, for example) no
  longer keeps a book in the Trash forever, or makes closing a "listen only"
  book fail. Kotoba removes the book and tries the leftover file again later
  (#62).
- **Vertical Japanese** in PDFs is read in the right order, without the small
  reading aids (ruby) next to the kanji. Such pages used to be skipped, or
  read column by column from the wrong side (#59).
- **Scanned books in other languages** are read with Tesseract's data for that
  language instead of always the English one: "Brücke" no longer becomes
  "Briicke". The Windows installer and the `.deb` include the languages the
  voices speak; on other systems, install the ones you need (see the README)
  (#58).
- **Scanned pages that cannot be read** because Tesseract fails now always make
  the import stop with the reason. A page with a small text stamp on it used
  to be imported with only that stamp (#60).
- **A word split over two pages** of a PDF ("hydra-" / "ulic") is read as one
  word (#66).
- **Very long sentences** in Spanish, French, Hindi, Italian and Portuguese
  are read to the end by Kokoro. The end of one could be left out.
- **Fixed: half of a change could be saved.** When something went wrong halfway,
  such as while moving bookmarks to a book's new text or reordering the queue,
  the part that was done could still end up in your library. Now all of it is
  saved, or none. (#165)

## 0.2.0 (2026-12-15)

The big one: **three more voice models** next to Kokoro (Kitten TTS, Zonos 3
and VoxCPM2), chosen per book, which also bring voices for Dutch, German and
other languages Kokoro doesn't speak. Audio generation and imports **recover
from crashes** by themselves, big scanned PDFs need far less memory, and the
AMD GPU install is half the size. Plus a batch of reading fixes (no more
split words, footnote numbers or "back" read aloud).

Also in the works, not released yet: a phone companion app.

- **Audio generation copes better with trouble that isn't the book's
  fault**: when the voice engine crashes mid-sentence, answers with
  garbage or with silence, or the disk is full, the parts it was working on
  are tried again later instead of failing for good. On a full disk Kotoba
  waits and carries on by itself once there is room again.
- **One crashed import no longer breaks the next ones**: if reading a book's
  text crashes (a damaged file, or too little memory), Kotoba starts its text
  reader again, so later imports work without restarting the app. A file
  that crashes it twice fails with a message that names it.
- **A damaged EPUB** with one unreadable chapter imports the rest of the
  book instead of failing with a raw "Error -3 while decompressing data".
- **The read-along highlight no longer jumps** when a voice model reports
  odd word times.
- **A cancelled or failed export no longer leaves parts "being made"**:
  before, the book's progress kept counting them as in progress until you
  generated the book again. The same goes for a book you deleted and
  restored while it was being made.
- **Big scanned PDFs need far less memory**: importing one could take 4 to
  7 GB, and now takes 1 to 2 GB.
- **No more "back" read aloud** after the pictures in Project Gutenberg
  books. For a book you already added, use Re-extract text in its Library
  menu.
- **No more words split in two** at a sentence end: on some books a
  sentence could end inside a word, so "tipstaff" was read as "tips taff".
  For a book you already added, use Re-extract text in its Library menu.
- **Footnote numbers no longer read aloud** in EPUBs that mark them only
  through their stylesheet (HarperCollins books, for example): "…removing
  shoes'. 40 In recent years" is now "…removing shoes'. In recent years".
  For a book you already added, use Re-extract text in its Library menu;
  audio for unchanged text is kept.
- **More voice models**: besides Kokoro you can now turn on Kitten TTS
  (15 languages, fast even without a graphics card), Zonos 3 (20 languages,
  more expressive) and, with a graphics card, VoxCPM2 (the most natural).
  Find them in Settings > Voices > Voice models. Each is downloaded only when
  you turn it on, with its size shown first, and "Remove download" frees the
  space again.
- **Choose the voice model when you prepare a book**: Library > Prepare
  shows every model that can read the book, how long each would take on your
  computer, and lets you download one right there. The times get more exact
  as Kotoba measures how fast each model runs on your computer. Every voice
  of every model has a short sample you can play there, also before the
  model is downloaded.
- **Dutch, German and more**: books in a language Kokoro doesn't speak
  switch to a voice model that does, if you have one turned on. The player
  tells you which one to turn on otherwise.
- **Numbers in other languages**: in a book that isn't in English, numbers,
  years, times and amounts are read in the book's language. Before, they
  were spelled out in English ("Om seven forty-five vertrok..."). Books you
  already added are fixed on the next start, and only the parts that change
  are prepared again.
- **Engines per book is Automatic or a number**: left empty, Kotoba adds
  engines while there's video memory to spare, as before. A number now means
  always exactly that many, started at once, where it used to mean "up to".
- With books on different voice models in the queue, Kotoba again prepares
  one book at a time. Before, each model prepared its own book at once.
- The highlighting follows the voice for the new models too: a small speech
  recognizer times each word, and also catches a sentence the model cut
  short, which is then made again.
- **A calm loading view in the reader**: while a book opens, the reader
  shows its cover, title and what it is doing, instead of a wall of grey
  bars. Fast opens show nothing at all.
- **Queue banner with the book's cover again**: the book being prepared
  shows its cover across the banner, fading into a dark panel with the
  progress, like Steam's downloads page.
- **Smaller AMD GPU install**: the ROCm runtime keeps GPU code only for the
  AMD GPUs in your computer, and drops a compiler Kotoba never uses: about
  8 GB on disk instead of 16 GB. An existing install is shrunk on the next
  start, without downloading anything. If you later put in a different AMD
  GPU, Kotoba downloads the runtime again.
- **No more stops after resuming**: after pressing play again (which rewinds
  a few seconds) or skipping back, the player could stop with a spinner at
  the end of every few sentences for a few seconds, although the audio was
  ready.

## 0.1.0 (2026-12-08)

The first public release of Kotoba: a fully local EPUB and PDF reader that reads aloud. Open a
PDF or EPUB and it reads the book aloud with a text-to-speech model running
on your own computer, highlighting each sentence as it is spoken. Nothing is
sent to the cloud.

### What it does

- **PDF and EPUB**, including scanned PDFs (OCR with Tesseract). Headers,
  footers, page numbers, footnotes, captions and tables are cleaned up, and
  chapters are detected.
- **Read-along playback**: the current sentence is highlighted while it is
  spoken. Audio starts after the first few sentences are ready; the rest is
  made while you listen.
- **Kokoro voices** in English (US and UK), Spanish, French, Italian,
  Portuguese and Hindi. Kotoba detects each book's language and picks a
  matching voice. Voice blends, previews and per-book voices.
- **Listening features**: speed control, sleep timer, bookmarks, skip
  back/forward, collections, listening stats, keyboard shortcuts and media
  keys.
- **Export** a book as an M4B audiobook (with chapters) or MP3.
- **Library folder**: point Kotoba at a folder of books and it imports them.

### Downloads

- **Linux**: AppImage (any distro), `.deb` (Debian/Ubuntu), and a
  `.pacman` package. An AMD GPU (ROCm) is used automatically when present.
- **Windows 10/11 (64-bit)**: an installer, CPU only.

### Known limitations

- Windows runs on the CPU only, and its installer isn't code-signed yet, so
  SmartScreen warns about it (More info > Run anyway).
- NVIDIA GPUs should work but have never been tested on real hardware.
- Only English, Spanish, French, Italian, Portuguese and Hindi have
  voices. Kotoba recognizes other languages (Dutch, German, ...) and says
  "Dutch isn't supported yet" in the player; such a book keeps the default
  English voice.
- The first launch downloads Kotoba's runtime (about 1 to 15 GB depending
  on your GPU) and, on first playback, the voice model (about 0.3 GB).

## Development history (before 0.1.0)

Kotoba was developed in a private repository before its first public
release. The notes below were kept during that time and are left here for
reference; none of these versions were published.

### December 2026

- Fix (Windows): on a fresh Windows the first start failed loading torch
  ("Microsoft Visual C++ Redistributable is not installed"). The installer
  now ships Microsoft's C++ runtime and puts it next to the runtime's
  Python.
- Fix (Windows): on a fresh Windows the first start could fail with
  "Downloading the text-processing models failed" (SSL
  CERTIFICATE_VERIFY_FAILED, as Windows fills its root certificate store
  on demand); the download now uses certifi's certificates.
- Experimental: `KOKORO_RUNTIME=onnx` runs the speech engine on ONNX
  Runtime instead of PyTorch, with the same voices, word timings and
  speed on the CPU. It's the groundwork for NPUs (AMD Ryzen AI, Intel Core
  Ultra), which still need their vendor's ONNX Runtime build and haven't
  been tested. See `apps/desktop/README.md`.
- The voice panel is one list now: search, a chip per language (plus
  Blends), ▶ preview, click to use. Voices that aren't downloaded yet are
  in the same list with a Download button: one click downloads the voice
  and switches to it. Deleting voices and making blends stay under
  "Manage voices…".
- Changing the voice of a downloaded book downloads it again in the new
  voice (the panel asks first). The old voice's audio is kept until the
  new one is complete, so switching back is instant, and then removed.
  Before, the book kept showing as downloaded, only the parts you played
  were made in the new voice, and the old voice's audio stayed on disk
  for good; the hourly cleanup now removes those leftovers too. A phone
  that has the book saved downloads it again in the new voice the next
  time it lists the library (connecting, opening the app, pull to
  refresh); until then it still plays offline in the old one. Before, it
  streamed the book from then on.
- First-run setup no longer sits on a dark "Downloading Kotoba's runtime"
  screen: the app opens straight away with a "Setting up Kotoba" popup
  that shows a progress bar, the current step, and how much is left
  (bytes, speed, time). Kotoba can be closed during setup: the next start
  continues where it stopped, including halfway through the 6 GB torch
  download for AMD GPUs, instead of starting over.
- Quitting (Ctrl-Q, or a signal) at a moment when no Kotoba process was
  running yet, such as from an error screen, could leave the app running
  with no window.
- Kotoba now uses the language it detects for each book (from the
  EPUB/PDF metadata, else from the text: en/es/fr/it/pt/hi). A new book
  still on the default voice gets a voice in its own language on its
  first extraction; a book you already chose a voice for keeps it. The
  player shows "Book is in Spanish · Change voice" when the voice speaks
  another language, and the voice picker lists that language first. The
  language is in a library card's tooltip too. Books added before this
  get their language filled in once at startup, without a voice change.
- Bilingual books: each chapter's language is detected too, and the
  Chapters list tags the ones in another language than the book (`ES`).
  A book without a language in its metadata is labelled by the language
  with the most text, not by its first pages. One voice still reads the
  whole book.
- Language detection knows many more languages: German, Dutch, Swedish,
  Danish, Norwegian, Catalan, Galician, Romanian, Polish, Czech, Finnish,
  Turkish, and by their script Japanese, Chinese, Korean, Russian,
  Ukrainian, Bulgarian, Greek, Hebrew and Thai. Before, a Dutch book was
  taken for French (Catalan and Swedish for Spanish, Galician for
  Portuguese) and would have got that voice; now it is labelled Dutch and
  keeps its voice. Languages no voice speaks aren't supported yet: the
  player says so ("Dutch isn't supported yet") instead of offering a voice
  change, since such a book is read with the voice's own pronunciation. Books already in the library are re-checked
  once at startup; their voice is never changed.
- Settings > Reading defaults has a voice per language ("Spanish books:
  Dora"). A new Spanish book gets that voice without asking; "Automatic"
  (the default) keeps picking the first installed Spanish voice.
- Choosing "Download" for a book whose audio was all made already (listened
  through, or read ahead while playing) left it in the download queue
  without ever showing it as downloaded, until Kotoba was restarted. It's
  marked downloaded at once now.
- Security fixes from a full review:
  - A paired phone could change any desktop setting, including the
    library folder, and so get every PDF/EPUB under the home folder
    imported and readable. The phone connection now passes only the four
    player settings the phone syncs, in both directions.
  - The Kokoro model (`config.json`, `kokoro-v1_0.pth`) is now downloaded
    at a pinned Hugging Face commit like the voices, not from whatever
    `main` points to.
  - torch 2.9.1 -> 2.14.1 (fixes published advisories). AMD GPUs now use
    the `rocm7.2` wheels and NVIDIA the `cu130` ones; torchaudio, which
    nothing used, is gone. Existing installs rebuild their Python runtime
    once on the next start.
  - The app page has a strict Content-Security-Policy, and the splash
    screen's actions are accepted from the splash window only.
  - CI actions are pinned to commit SHAs.
- Downloaded audiobooks keep their title's own letters in the file name
  (`Łódź 山田.m4b`, not `_d_ __.m4b`); only characters Windows forbids are
  replaced, and Windows device names like `CON` get a leading `_`.
- Fix (Windows): a network path (`\\server\share`) typed as the library
  folder is now refused before Windows connects to that server; before,
  checking it opened an SMB connection, which can hand the server the
  user's NTLM password hash. `~\Books` now works as a library folder path.
- Fix (Windows): the first start could stop at "Something went wrong"
  (`EPERM ... runtime\cache`) when Windows still held a file uv had just
  downloaded. Removing that cache is now best effort, retried, and done on
  every start, so it never blocks startup and leaves no 800 MB behind.
- Fix: packages built by CI (all 0.3.0 downloads) were missing the
  proper-name pronunciation dictionary (`engines/kokoro/data/cmudict.dict`,
  caught by a too-broad `data/` gitignore), so synthesis failed on text
  with names. It is committed now, and the desktop build refuses to
  assemble without it.
- Windows (CPU only, ADR 0037): a per-user installer,
  `Kotoba-<version>-windows-x64-setup.exe`, built by CI and attached to
  releases. Unsigned for now (SmartScreen asks to "Run anyway"); ffmpeg,
  espeak-ng and tesseract come from one `winget` command the app shows on
  first launch. See the README's Windows section.
- Desktop: Settings > Performance > "Speech engine runs on" picks where the
  speech engine runs: Automatic (the default: NVIDIA, then AMD, then CPU),
  NVIDIA GPU (CUDA), AMD GPU (ROCm) or CPU. It applies after a restart,
  which the setting offers. If the picked GPU isn't found, Kotoba runs on
  the CPU and says so (with "Don't show this again").
- Fixes from a Windows stress test (most found on Windows, one everywhere):
  - Kokoro's pronunciation of words it doesn't know ("church"-like sounds
    came out wrong) and non-English text outside the Windows code page
    (Hindi was silent): espeak-ng now gets its text on stdin as UTF-8;
  - Hindi on Windows no longer picks an MBROLA voice that can't run;
  - OCR of scanned PDFs works for Windows users whose name has letters
    like Ł, Пё or 山田 (tesseract now reads the page from stdin);
  - the "install the missing programs" command also works pasted into
    Command Prompt, not only PowerShell;
  - exporting a book as m4b and mp3 at the same time no longer fails one of
    them with a database error;
  - Windows: the api and engine bind their own loopback ports (no moment in
    which another program could take one), and the API schema pages need
    the app's token like everything else;
  - Windows: the library finds books in folders deeper than 260 characters
    and no longer lists a book many times through a folder junction;
  - export files nothing refers to any more (deleted while downloading,
    or left by quitting mid-export) are cleaned up after an hour;
  - Windows: uninstalling asks whether to delete the library, models and
    runtime too (default: keep them); phone pairing keys are kept out of
    the roaming profile;
  - an upload named like `a:b.pdf` keeps "a:b" as its title on Windows.
- Phone app as an offline player, tested end to end without the computer
  (new `just mobile-offline-e2e`):
  - the Library works offline and shows only the books on the phone
    (shelves, search and Continue included) instead of "Can't reach
    Kotoba"; online it is unchanged;
  - skip intervals, auto-rewind and "start at the first chapter" can be
    changed offline; the change reaches the desktop on reconnect;
  - a book still downloading no longer stops at the first part that isn't
    on the phone: it skips to the next saved part;
  - fixes: an error closing a book that was only looked at, the
    "Bookmark saved" message laid out off-screen behind the player, and the
    Downloads "On this phone" size counting books still downloading.
- Phone app polish from an offline audit:
  - books listened to on the phone count in the Library with how far you
    are ("25% read" under the Continue covers, "25%" in the grid), worked
    out on the phone, not only from the computer's history;
  - the app opens on the Library; the tabs are Library, Downloads, Settings;
  - 48dp touch areas for the player chips, shelf chips, speed buttons and
    Settings buttons; Downloads status lines and headers wrap at large text;
  - a brief "Skipped a part that isn't on this phone yet" in the player;
  - offline: no Select (downloading needs the computer) and no devices
    button; "your computer was 77% done" as last known; search misses say
    "on this phone"; Settings storage reads "2 books, 1 downloading";
  - pictures in the read-along text are one labelled TalkBack item;
  - the screen stays on while the read-along text is showing and the book
    plays, for up to 15 minutes since the last touch (paused, text hidden
    or player closed: the phone's own timeout).

- Experimental NVIDIA GPU support, **untested on real hardware**: with the
  proprietary NVIDIA driver loaded, the desktop app installs a CUDA 12.8
  runtime (new `apps/desktop/runtime/requirements-cuda.txt`) and runs the
  engines on the GPU; free video memory is read through NVML so the engine
  pool scales as on AMD. `KOTOBA_FLAVOR=cuda` forces it, `=cpu` gets
  around it. See the README's "NVIDIA GPUs: untested".

- Faster book preparation on a GPU (ADR 36): queued books are now prepared
  one at a time, with every engine in the pool working on the same book,
  instead of one engine per book. One Kokoro engine leaves most of a GPU
  idle (~45x realtime on an RX 7900); four together reach ~107x, so a
  single book finishes about 2.4x sooner. How many engines run is still
  decided automatically from free video memory and the learned pool size;
  the Queue page now shows how many are running ("39 in the queue ·
  4 engines"). Settings > Performance > "Prepare up to N books at once" is
  now "Engines per book" (empty = no limit; a value you set before still
  caps the pool).

### November 2026 (prepared as "0.3.0", never released)

Everything from here down to the 2026-10-27 entries.

### Local API locked to the desktop app (ADR 29), no TCP port (ADR 30)

- Smaller audio files:
  - Settings > Storage > "Audio quality": Smallest files (16 kbps), Small
    files (24 kbps, the new default), Balanced (32 kbps) or Best (48 kbps,
    what every earlier version used). 24 kbps halves the size of new audio
    with no audible difference for Kokoro's 24 kHz speech; existing installs
    switch to it too. Applies to audio made from then on; parts already made
    keep theirs. Schema 36 adds `settings.opus_bitrate_kbps`.
  - Padded Ogg/Opus (the `.opus` route, phone bundles) is made per request
    and no longer saved: each `.pad<ms>.opus` was a full second copy of the
    part (4.5 GB on a 24 GB library). The first start deletes the saved ones.
  - Word timings are stored compact (`"v": 2`: each word
    `[char_start, char_end, s_ms, e_ms, w]`), about a third of the old size;
    the first start rewrites the existing ones in the background. The
    `.json` route and bundles still send the old shape, so phones and the
    web app are unchanged.
- The global GPU mode (Full / Balanced / Paused) is gone (ADR 35). Each
  book's audio mode, the engine pool scaler and the VRAM governor cover what
  it did; idle engines now always unload after ~60 s; "Pause all downloads"
  is the one pause. Queued books are prepared without switching to Full
  first. Schema 35 drops `settings.gpu_mode` (a stored "paused" becomes
  `downloads_paused`); `gpu_mode` is gone from `GET /api/settings` and
  `GET /api/generation`, and `PUT /api/settings` ignores it.
- Phone: select several books in the Library and download them all at once.
  Long-press a book (or tap the Select action) to start selecting; Select all
  takes every book in the current view; Download saves each one like its own
  "Download for offline listening", skipping books already on the phone.
- Phone: the Downloads tab is laid out like the desktop's Queue (cover rows
  under "Downloading", "Preparing on your computer", "Paused" and "On this
  phone", each with a count). A book whose parts are coming to the phone is
  under Downloading; one the computer is still making audio for is under
  Preparing, with the computer's progress, time left and place in line. The
  desktop's queue shows there too, read through a new read-only phone route,
  `GET /api/generation`.
- Phone: "On this phone" in Downloads is one row per book, like a video
  app's downloads: cover with how far you are along its bottom edge, title,
  author, "18 h 11 m left · 399 MB". Tap opens it; the check button has
  Play and Delete download. No more "Saved parts" / format chips.
- Phone: the book page is gone. Tapping a book opens it in the player, paused
  where you left off (the saved copy, else streaming from the computer); a
  book that can't play yet says why. The Linux dev build (`just
  mobile-linux`) plays audio through libmpv (`just_audio_media_kit`). The
  player's ⋮ menu has Bookmarks, Download to this phone, and Save as
  audiobook file (M4B) / MP3; download progress lives in Downloads. Holding a
  book (also in the Continue row) starts selecting books.
- Phone: deleting a book that was still downloading also takes it out of the
  computer's queue (new `DELETE /api/docs/{id}/synthesis/all`, allowed for
  the phone), but only if the phone's download put it there: `POST
  synthesis/all` now returns `added`, and a book the desktop user queued
  stays queued.
- Fixed phone downloads of a book whose audio was partly gone on the computer
  (e.g. parts made stale by a re-extraction) waiting forever: the computer
  still counted those parts as made, so it never queued the book.
  `synthesis/all` now puts such parts back to be made, and the progress
  counts a part as made only when its audio is really there.
- Fixed phone downloads failing with "No connection from the desktop" when
  several books download at once: the phone asked for more connections than
  the desktop opens (8), now it keeps to 6.
- Fixed a fully prepared book staying in the queue forever. When the pool
  scaler removed an engine just as a part's audio was being written, the part
  was reset to "pending" although its audio was on disk, so it was never redone
  and the book never completed. The scale-down requeue now records such a part
  as ready, and the startup repair also heals `pending` rows whose audio
  landed.
- Faster phone downloads: the phone now fetches up to 40 parts (audio and
  word timings) in one request (`POST /api/docs/{id}/audio/bundle`, allowed
  through the phone proxy) instead of two requests per part, and saves
  parts while the rest are still arriving. The desktop does the per-book
  lookups once per batch and the padding and file reads off the event loop.
  A phone talking to an older desktop falls back to part by part.
- Phone downloads about 2.4x faster again (163 MB book on the laptop: ~20
  -> ~47 MB/s): 200 parts per request instead of 40, and the parts already
  known to be ready now go in back-to-back requests, with the computer's
  list (a whole-book durations request) looked at again only once they are
  in or every 15 s, instead of before every request. A part's word-timings
  `.json` is no longer synced to disk on its own (a damaged one reads as no
  word timings); its `.opus`, which marks it saved, still is.
- Fixed from a stress test (all 66 books of a 24 GB library downloading to
  the phone at once):
  - Nothing came through for the first ~20 s and the phone took the
    computer for gone: each book's `synthesis/all` used an HTTP client of
    its own, which needed a socket beyond the 8 the desktop gives a phone.
    It now goes through the shared client; the pairing client is closed
    after pairing instead of holding a socket.
  - The phone's connection pool counted sockets the HTTP client had
    destroyed as still in use (46 "in use" with 8 real), so it could not
    tell the computer was gone.
  - api: the readiness cache behind `/audio/durations` and the bundle
    route (200k entries) was cleared outright when full; a library with
    more parts than that thrashed it, and a long book's durations took
    11.8 s instead of ~1 s. It now drops the least recently used entries.
  - Books waiting on the computer looked again every 4 s, each look asking
    for the book's whole durations list; ten of them left the api too busy
    to send audio (60 of 400 requests). A waiting book now looks again
    after 4 s, then twice as long each time until 60 s, and back to 4 s
    once a part comes in.
  - api: "which parts of this book are ready" (a folder listing and a check
    per part, ~1 s for a long book on a busy desktop) is remembered per
    book while its audio folder and chunk list are unchanged, and so is
    each book's synthesis summary (also keyed on its per-state row
    counts). The queue (`GET /api/generation`, polled by the desktop Queue
    page and the phone's Downloads) summarizes every queued book; with 27
    books queued from the phone, more than the 16 chunk lists kept parsed,
    every read re-parsed them all: ~3 s, now ~0.3 s (the book being
    generated is the one still computed). `synthesis/all` only
    republishes the queue when it changed it.
  - api: queue changes (add, remove, reorder) could undo each other when
    they ran at once: deleting all downloads on the phone left 5 of 27
    books in the computer's queue. They now run one at a time.
  - Phone: "Delete download" waited for the book's requests still out to
    the computer (its text and pictures, one by one), up to a minute on a
    busy computer. It now waits only for writes already under way; nothing
    is written after it.
  - Desktop phone proxy: a fresh api connection per request; reusing idle
    ones raced uvicorn closing them ("Kotoba api unreachable: read
    ECONNRESET", a 502 for the phone).
  - Engines: the Kokoro engine grew from 5.9 to 13.8 GB over an hour of
    CPU synthesis. oneDNN (PyTorch's CPU kernels) kept a compiled kernel,
    with its own copy of the weights, per input shape, up to 1024 of them,
    and every chunk is a different length; and glibc gave the server's
    request threads heaps of their own (136 heaps holding 5.2 GB after 15
    minutes), keeping what each request freed. `common.run` now sets
    `ONEDNN_PRIMITIVE_CACHE_CAPACITY` to 64 before torch loads and allows
    two heaps, and the server hands freed heap memory back after each
    request (`common/cpu_memory.py`; values already in the environment
    win).
  - Phone memory: every saved book kept its whole chunk list in memory
    (~140 MB for 66 books, 357k parts). A book now lets go of it once it
    is complete, and between looks while it waits on the computer or is
    paused; it is read back from disk when needed. The Downloads list's
    timeline maps (for "X left") are kept for the 12 most recently shown
    books instead of every book. 66 restored books: +136 MB -> +14-22 MB.
  - Phone: a book that has its turn and is fetching its chunk list, text
    and pictures shows "Setting up on this phone…" instead of "Queued".
- Fixed phone downloads that never got going with many books queued: every
  book started at once (20 books x 2 requests over the phone's 6 connections
  to the desktop), requests timed out waiting for a connection, and the
  liveness check -- stuck in the same line -- took the desktop for gone,
  restarting every download. Now at most 4 books download at once, one
  request each (the rest show "Queued"), the liveness check has a
  connection of its own, and a single timed-out request no longer drops
  the connection.
- Fixed slow phone downloads (a few hundred KB/s). Every request for a
  part's audio or word timings re-read and parsed the book's whole
  `text.json` on the api's event loop to work out that part's trailing
  pause, so each took 0.3-0.9 s while books were being prepared. The pause
  table is now cached per book (until its chunks, text or skip settings
  change) and built off the loop; those requests take ~1 ms.
- Phone fixes from an app audit (`docs/mobile-audit-2026-11-30.md`):
  deleting a book mid-download no longer brings its files back; looking at a
  book in the Library no longer stops the one playing; changing a book's
  voice on the desktop no longer stalls its phone download or mixes voices;
  a streamed book reopens where you were (position saved per sentence, not
  in milliseconds); landscape read-along no longer scrolls the controls off
  screen; failed file downloads have Retry; cancelling a finished export's
  transfer no longer leaves a stuck row or leaked files; Back closes Library
  search instead of the app; deleting a bookmark offers Undo.
- Phone: clearer wording. Errors go through friendly messages instead of
  raw exceptions and status codes; uploads say "send" throughout; progress
  shows percentages ("your computer is 44% done") instead of part counts;
  the empty Downloads and Library pages say how to get books there.
- Phone: TalkBack labels for icon buttons, sliders, chips and Library
  selection; headers and live regions; layouts hold up at 2x text; better
  contrast (light `onSurfaceVariant` #68686D, slider tracks, read-along
  highlight); "Remove animations" respected in read-along. Offline, the
  Library marks and shelves the books on this phone.
- Phone: faster and lighter. Hidden tabs no longer rebuild on download
  ticks; covers decode at display size with a bounded cache; the player
  rebuilds only what changes; startup runs independent steps in parallel;
  big JSON parsing moved off the UI isolate; polls and timers stop while
  paused or in the background.

- Relicensed from PolyForm Noncommercial 1.0.0 to AGPL-3.0-or-later (ADR 34).
- Removed `voice_kind` from the engine `/info` contract (both schema files, the
  api's engine status, tests, web types) and the dead `timing_source == "aligned"`
  branch in `engines/common/guard.py`; Kokoro is the only engine.
- The desktop app no longer listens on any TCP port. The api and the Kokoro
  engine run on unix sockets (`$XDG_RUNTIME_DIR/kotoba/{api,engine}.sock`,
  directory 0700; env `ENGINE_UDS`, `uvicorn --uds`), and the window loads
  `kotoba://app`, served by the Electron main process: web files from the
  build, `/api/*` proxied over the socket with the launch token. The
  renderer's other network access is blocked. Compose and `uv run` keep TCP.
  New env: `ENGINE_UDS`, `KOTOBA_ALLOWED_HOSTS`, `ENGINE_ALLOWED_HOSTS`
  (extra accepted `Host` names, comma separated). This also fixes the
  compose stack's 421 from the engine (`ENGINE_ALLOWED_HOSTS=engine-kokoro`).
  UI localStorage from earlier desktop versions is not carried over (new
  origin).

- Cleanup of removed-engine leftovers: the dead `aligned` word-timing source
  is gone (a non-native source now reports `interpolated`, in the engine
  schemas, timings, web types and schema comments); schema 17 swaps the
  redundant `idx_chunk_audio_doc_id` for
  `idx_chunk_audio_doc_engine_voice_speed`; `test_global_events_stream_connects`
  no longer hangs.
- The api and the Kokoro engine now check `Host` (127.0.0.1/localhost, else
  421) and `Origin`/`Sec-Fetch-Site` (cross-site, else 403), and require a
  per-launch bearer token on everything but the health endpoints. The
  desktop app generates the token and injects it into its own requests.
  New env vars: `KOTOBA_API_TOKEN` (api), `ENGINE_TOKEN` (api and engine),
  `KOTOBA_MAX_UPLOAD_BYTES` (default 1 GiB; was a fixed 200 MB). Unset
  tokens mean dev mode with a logged warning.
- Uploads are sniffed (`%PDF-` / `PK\x03\x04`, else 415). The audio `e`/`v`
  query params are validated (422), the SPA fallback can't serve files
  outside the static dir, external links open only if http(s), and Kokoro
  voice packs download at a pinned HF revision.

### Qwen3-TTS removed

- The Qwen3-TTS engine is gone: `engines/qwen3tts`, its compose service
  (`engine-qwen3tts`, :8103), catalog entry and model prefetch, the CTC
  forced aligner (`engines/common/align.py`) that only it used, and the
  engine-switch/outage e2e tests. Kokoro is the only engine. The generic
  engine-pool/VRAM machinery stays. See git history to bring it back.

## 2026-10-27 — the desktop app runs natively, without Docker (ADR 28)

- The app no longer needs Docker. On first run its bundled `uv` builds a
  Python runtime in `~/.local/share/kotoba/runtime` from pinned, hashed
  lock files (`apps/desktop/runtime/`): ~1.3 GB for CPU, ~15 GB with an
  AMD GPU, instead of a 21 GB image. The api and the Kokoro engine run as
  native processes on 127.0.0.1 and stop when the window closes.
- AMD GPUs work without any ROCm install (the torch wheel bundles it);
  the user must be in `render`/`video`. If they aren't, the app says how
  to fix it or runs on the CPU instead. `KOTOBA_FLAVOR=cpu|rocm`
  overrides detection.
- ffmpeg, espeak-ng and tesseract (+ English data) now come from the
  distro: the deb/pacman/AUR packages depend on them, and the AppImage
  refuses to start without them and shows the install command.
- GHCR images retired: `scripts/release-images.sh` is gone, and a release
  is the app packages only. `scripts/lock-desktop-runtime.sh` and
  `scripts/assemble-desktop-resources.sh` are new.
- lxml comes from the PyPI wheel on the user's machine (no longer
  redistributed by Kotoba, so the source build isn't needed there).
  `THIRD_PARTY_NOTICES.md` now separates shipped, installed-on-first-run
  and distro-provided components.
- textpipe uses `$NLTK_DATA` for punkt when set, instead of writing into
  its own package dir. The engine's bind address is `ENGINE_HOST`
  (default unchanged).

## 2026-10-27 — `balanced` GPU mode replaces `shared`, and is the default

- New `gpu_mode="balanced"`: keeps ~15 min of audio buffered ahead of the
  playing document, stops, and only refills (in one burst, back to
  15 min) once the buffer drops below ~5 min, so engines unload between
  bursts instead of staying loaded all session. One replica only; books
  set to Generate wait for `full`.
- `shared` (2 chunks ahead) is gone. Schema v16 moves a stored `shared`
  or `full` to `balanced`; `paused` is kept. `full` is still there for
  generating whole books.
- The unused `SCHEDULER_LOOKAHEAD` env var is removed.

## 2026-10-18 — second PDF corpus run; ADRs 26 and 27 accepted

- 51 more real-world PDFs (about 30 producers, nine languages incl.
  Chinese and Japanese) through old vs new PDF extraction; the 16
  native-text regressions and one crash it found are fixed with tested,
  general rules (running heads, unruled statistical tables, contents
  pages, magazine columns and frames, pseudo-code boxes, CJK prose,
  Ghostscript all-bold fonts, ruby). The four PDF goldens are unchanged.
- The api image builds lxml from source against Debian's libxml2, so no
  statically linked GNU libiconv (LGPL) ships; EPUB output is identical.
- ADRs 26 and 27 accepted: the release can go out once the owner makes
  the repo and images public and creates the AUR account.

## 2026-10-17 — textpipe: PyMuPDF and EbookLib replaced (no AGPL left)

- PDF extraction now runs on pypdfium2 + Kotoba's own layout heuristics
  (`textpipe/pdf_heuristic.py`) with Tesseract via pytesseract for
  scanned pages; PyMuPDF/pymupdf4llm/pymupdf-layout are gone. 3-13x
  faster at about a quarter of the memory on a 20-PDF corpus, same
  chapters on the samples. The PDF goldens were regenerated after review
  (paper.pdf inline math/whitespace and front-matter/footnote
  reclassifications, scanned.pdf OCR words, three block kinds in
  book.pdf). Known gaps: `docs/known-gaps-pdf.md`.
- EPUB import reads the container with textpipe's own
  `epub_reader.py` (zipfile + lxml) instead of EbookLib; identical output
  on 60 real EPUBs.
- A password-protected PDF still gets the friendly "password-protected"
  error (pdfium's "Incorrect password" is now recognised).
- ADR 26 records the outcome (still Proposed).

## 2026-10-16 — kokoro: espeak-ng as a separate program, no GPL Python deps

`misaki[en]` pulled in `phonemizer-fork` and `espeakng-loader` (both
GPL-3.0), which load `libespeak-ng.so` into the engine process for English
out-of-vocabulary words and for all non-English Kokoro voices. The kokoro
image now installs misaki without the `[en]` extra (kokoro itself
`--no-deps`, its real deps listed), and `engines/kokoro/espeak_cli.py`
runs misaki's own `misaki/espeak.py` against a backend that calls the
`espeak-ng` CLI from `engines/base` via subprocess. The build fails if
`phonemizer` or `espeakng_loader` is importable.

- Pronunciation unchanged: same espeak-ng 1.52.0 and dictionaries as
  espeakng-loader bundled; ~1,800 words/sentences (all six languages,
  punctuation and clause-boundary edge cases) compared old vs new with no
  differences. One subtlety handled: the CLI prints phonemes after
  espeak's intonation pass, which adds a primary stress to clauses that
  have none ("hmm" -> hˈəm); every clause is ended with an SSML
  `<break/>`, the one clause type that pass skips.
- Cost: ~15 ms per uncached espeak call (vs ~0.15 ms in-process); results
  are cached per string. Typical English text calls it a handful of times
  per chunk, small next to synthesis.
- `attrs` is now an explicit dep: kokoro imports it without declaring it.

## 2026-09-29 — docs/repo: strip everything superseded by the desktop app

The Electron app (previous entry) is now the only way to use Kotoba, so
the install/deploy surface it replaced comes out rather than living on as
a second, unused path:

- **Kubernetes/minikube** — `k8s/`, `scripts/minikube-up.sh`,
  `scripts/minikube-down.sh`, `scripts/k8s-smoke.sh`, every `just k8s-*`
  recipe. Was a way to test the compose stack under kustomize; nobody
  runs Kotoba that way and it doubled the deployment surface for every
  change.
- **`scripts/start.sh`** — superseded by `scripts/up.sh` / `just up`.
- **`spikes/clientside-speed/`** — the finished M7.0 spike that led to
  ADR 9 (MediaSource playback). Its findings live in the ADR; the spike
  code was reference material, not something run again.
- **`install.sh`** — the `curl | bash` one-liner. Users get the desktop
  app now; developers clone and `just up`.
- **The always-on server instance** — `scripts/deploy.sh`,
  `scripts/server-down.sh`, `scripts/library-sync.sh`, `just
  deploy`/`server-down`/`library-sync`, the persistent `tailscale serve`
  mapping, and the laptop<->server library-folder sync. There is no
  "production" checkout of Kotoba anymore.

**Kept**: `arch-server` as a build/test machine — `scripts/remote.sh` /
`just remote <recipe>` (still how tests run, since the laptop has no GPU)
and `scripts/release-images.sh` / `scripts/release-app.sh` (release
builds still happen there, for the same reason deploys used to). `just
up` / `just dev` / `scripts/up.sh` / `scripts/doctor.sh` are unchanged as
the developer route. Chatterbox, Qwen3-TTS and TADA are unchanged
(repo-only, not in the desktop app).

**Also not removed, despite looking related**: the Kokoro replica-pool
*code* (`apps/api/app/services/engines.py`, `scheduler.py`,
`engines.yaml`'s `replica_urls`). Only the pool as *deployed* — the
`engine-kokoro-2..6` containers, `KOKORO_REPLICAS`, `ENGINE_URLS_KOKORO`
— goes away; the deployment now runs a single Kokoro container, which the
pool-aware code handles the same as it always handled a pool of one. The
code stays dormant rather than deleted so it isn't rewritten from scratch
if a multi-replica deployment ever comes back.

Docs updated to match: `README.md`, `CLAUDE.md`, `PROGRESS.md`,
`docs/architecture/` (`workspace.dsl`, the prose docs, ADR 11 and ADR 21
status notes), `docs/desktop-app-plan.md`.

## 2026-09-29 — desktop: Kotoba becomes an Electron app (in progress)

`install.sh` + `just up` is a fine route for a developer or a server, but
it asks a normal user to run a shell script, own a git checkout, and keep
a terminal concept in their head. The goal now is an app: install it,
open it, close the window and everything stops.

A proof of concept (`apps/desktop/main.js` + `splash.html`) confirmed the
approach — ~10 s from click to a working app on a CPU-only laptop,
`docker compose down` on close — and that became a full plan
(`docs/desktop-app-plan.md`, branch `easy-install`), now being built in
five parallel workstreams: the desktop runtime modules
(`apps/desktop/src/*`), the main process and UI, packaging
(electron-builder: AppImage/deb/pacman), prebuilt GHCR release images,
and this documentation pass.

- `docs/architecture/decisions/0025-electron-desktop-app.md` — the
  decision record: Electron over Tauri (MediaSource/WebM playback vs.
  WebKitGTK's GStreamer dependency), Docker kept, prebuilt
  `linux/amd64` images from GHCR versioned to the app's own
  `package.json`, Linux x86_64 only, per-user data under
  `~/.local/share/kotoba`, the stack living only while the window is
  open.
- `README.md` — "Installation" now leads with the desktop app
  (prerequisites, download, data location, GPU, updating); the previous
  `install.sh` one-liner route moves down as "From source (developers /
  servers)", unchanged.
- `apps/desktop/README.md` — new: layout, dev mode (`npm start` against
  the repo's local images), tests (`npm test`, `node --test`, docker
  mocked), and how a release ties the app's version to the GHCR image
  tags it pulls.
- `CLAUDE.md` — new "Desktop app" section: what it is, that (unlike
  everything else in this repo) it's meant to run on the laptop, and
  that releases/images are still built on `arch-server`.

Not yet true: no release has been published, so the README's download
links point at GitHub Releases with a "coming" note, not real URLs.

## 2026-09-28 — install: one command on any Linux box with Docker

Getting this running anywhere but arch-server meant editing hardcoded
GPU group IDs, knowing to start fewer Kokoro replicas on CPU, and
guessing when the app was up. `just test` also tried to ssh to
arch-server from any clone.

- `install.sh` — the one-liner (`curl -fsSL …/install.sh | bash`), in the
  style of Claude Code's installer. On Arch it pacman-installs whatever is
  missing (docker, compose, buildx, just, git), enables Docker, adds the
  docker group, clones or updates `~/Kotoba`, and runs `scripts/up.sh`
  (through `sg docker` if the group is new). The body is in `main()`,
  called last, so a cut-off download runs nothing. Re-running it is the
  update. Also works as `./install.sh` from inside a clone, and falls back
  to an ssh clone while the repo is private. Tested in a clean
  `archlinux` container: packages, Docker and the group all set up.
- `scripts/doctor.sh` (`just doctor`) — preflight: docker, daemon access,
  compose v2, buildx, curl, GPU, disk, RAM, ports. Each problem comes with
  a fix-it hint.
- `scripts/up.sh` (`just up`, also usable without `just`) — doctor, then
  the base image build, then start api + `KOKORO_REPLICAS` Kokoro
  containers, then wait for `/api/health` and print the URL. Fewer than 6
  replicas sets `ENGINE_URLS_KOKORO` so the api only uses containers that
  exist.
- `scripts/detect-gpu.sh` — writes `VIDEO_GID`/`RENDER_GID` (read by
  `compose.gpu.yml`'s `group_add`, which used to hardcode 983/987) and a
  default `KOKORO_REPLICAS` (6 GPU, 1 CPU) to `.env`.
- `scripts/on-server.sh` — runs locally when `arch-server` doesn't
  resolve, so `just test` works on other people's clones. On the
  maintainer's laptop it still hands off to the server.
- `engines/kokoro/Dockerfile` — spaCy's `en_core_web_sm` is installed at
  build time. misaki used to download it from GitHub on the first
  `/load`, once per fresh container, and a blocked GitHub meant a voice
  that silently never loaded. Verified: the image synthesizes with
  `--network none`.
- `doctor` also checks that PyPI, GitHub downloads and Hugging Face's CDN
  are reachable. A VPN (Proton, on the maintainer's laptop) resets
  connections to the last two while the rest of the web works.
- `scripts/smoke.sh` — posts `/synthesis/priority` for its chunk. Audio is
  only made on request now, so the smoke test waited forever on a 404.
- README: the Prerequisites + Quickstart sections are replaced by one
  Install section.

## 2026-09-29 — dev: tests run on the laptop; arch-server is opt-in

With the Electron desktop app running the stack locally, forcing every
test run onto `arch-server` stopped making sense.

- Removed `scripts/on-server.sh` (the `just test`/`contract`/`e2e`
  redirect to `just remote`) and the `claude-guard.sh` `PreToolUse` hook
  plus `.claude/settings.json`.
- CLAUDE.md "Running things": run tests locally in short segments (one
  file or `-k` test, a sentence or two for synthesis), not the full suite.
- `just remote`, `just deploy` and `just server-down` stay, used only on
  purpose. ADR 21 marked superseded.

## 2026-09-28 — api: synthesize at 1.0x only; stop re-encoding for playback speed

Playback speed has been the browser's `playbackRate` since M10.3, and the
player only ever fetches 1.0x audio. The scheduler never caught up: it
still queued work at each document's `speed`, so a book set to 1.5x got
its 1.0x audio made **and** an ffmpeg `atempo` re-encode of every chunk
that nothing played. That meant one extra ffmpeg run per chunk and double
the disk space for any book not at 1.0x. See ADR 24.

- `apps/api/app/services/scheduler.py` — jobs are keyed on
  `audio_store.BASE_SPEED`, never `doc["speed"]`. The `speed != 1.0`
  branch of `_run_job` and `_ensure_base_speed` are gone.
- `apps/api/app/routers/documents.py` — `GET /docs/{id}/chunks` reports
  readiness at 1.0x. It used the document's speed, so a 1.5x book showed
  chunks as not ready while their 1.0x audio sat on disk.
- `apps/api/app/services/audio_store.py` — `derive_speed_variant`,
  `apply_atempo_opus` and `_atempo_factors` deleted. `status()` keeps its
  `derived_from` check for non-1.0 files already on disk.
- Tests: the derivation tests are removed; new ones check that a 3.0x
  document is synthesized and stored at 1.0x only, and that `/chunks`
  readiness uses 1.0x.
- Docs: ADR 24 added, ADR 8 marked superseded, the Structurizr model and
  `06-data.md` updated, stale comments in `export.py`, `routers/audio.py`
  and `scripts/prune.sh` corrected.

**Not done:** old non-1.0 speed directories stay on disk, and `just prune`
keeps any that `chunk_audio` lists as ready, so it will not free that
space yet.

Verified locally with `KOTOBA_FORCE_LOCAL=1`, one file at a time:
audio_store 7, scheduler 67, export 13, audio_router 15, prune 4,
generation 19, and the two affected documents tests, all passing. The
full suite has not been run on the server — it was suspended at the time.
## 2026-09-28 — "Listen only": uploads you don't want to keep

A setting for books you only want to hear, not keep. With **Settings →
New uploads → Listen only** on, a new upload is discarded as soon as
you're done with it: closing the reader, or opening another book,
deletes it for good. It skips the Trash, since not keeping it is the
point. Library-folder books are never affected.

- `documents.ephemeral` / `last_active_at` and
  `settings.default_ephemeral` (SCHEMA_VERSION 14). An upload copies
  the setting; library imports are always 0.
- `DELETE /api/docs/{id}` on an ephemeral document hard-deletes it
  (`trash.purge_document`, split out of the purge loop) instead of
  soft-deleting.
- The frontend sends that DELETE from `closeDocument`/`openDocument`
  (`store/reader.ts::discardIfEphemeral`). A tab closed mid-listen never
  sends it, so the hourly trash purge also sweeps any ephemeral document
  with no position write for `EPHEMERAL_IDLE_HOURS` (24h). A reload
  keeps the book.
- The reader shows a banner on a listen-only book with **Keep this
  book**, which PATCHes `ephemeral: false`. That's one-way: making a
  kept book ephemeral would let a close bypass the Trash, so it 400s.

## 2026-09-28 — web: drop the mobile PWA; this is a desktop app

Kotoba targets computers. The offline phone app built as M7 was real and
worked, but it doubled the surface every playback, caching and position
change had to be reasoned about, for a target nobody was asking for.

Removal cost three small edits, which is the whole point of how M7 was
arranged: the dependency ran one way. `mobile/` imported 14 modules from
`src/`; `src/` knew it existed in exactly one guarded line.

- `apps/web/mobile/` — deleted, 39 files / 10,062 lines: the service
  worker and its pure routing table, the IndexedDB store, the download
  manager, the offline outbox, the mobile shell, the manifest and icons,
  and their tests.
- `apps/web/src/main.tsx` — the `VITE_MOBILE`-guarded dynamic import of
  `mobile/entry.ts` is gone; the file just mounts `<App />`.
- `apps/web/vite.config.ts` — drops the PWA asset-copy plugin and the
  whole `mode === "sw"` build branch. One build again, not two.
- `apps/web/package.json` — `typecheck:mobile` / `typecheck:sw` removed;
  `build` is back to `tsc --noEmit && vite build`.
- `apps/api/Dockerfile` — `ENV VITE_MOBILE=1` removed from the web-build
  stage.
- `apps/web/index.html`, `src/api/client.ts`, `src/api/client.test.ts` —
  comments that pointed at deleted files rewritten. `client.ts` also still
  described `player/timeStretch.ts`, itself deleted back in M10.3; fixed
  in the same sentence.

**Deliberately kept** — desktop features that only look mobile:
`player/MediaElementEngine.ts` and `GET .../audio/{chunk}.webm`
(MediaSource playback, M10) and `player/mediaSession.ts` (media keys,
headsets, MPRIS).

Verified: `npm run build` clean (69 modules; no `sw.js`, no
`manifest.webmanifest`, no `icons/` in `dist/`), and 533 tests across 38
files pass. The full suite has not been run on the server — it was
suspended at the time.

Architecture model updated to match (`docs/architecture/`): three
containers, two component views and one dynamic view removed, ADR 16
marked superseded, ADR 23 added recording this.

## 2026-09-22 — player: OS media controls (headset play/pause) actually work

Playing a book never registered as playing audio with the OS, so a
Bluetooth headset's double-tap, the keyboard's media keys and
`playerctl`/MPRIS had nothing to control.

The player's Media Session integration existed but was anchored the wrong
way. A browser only grants a page an OS media session once a real
`<audio>`/`<video>` element is playing genuinely non-silent media;
`AudioEngine` schedules raw `AudioBufferSourceNode`s, which never counts.
The previous attempt routed the engine's master gain into a
`MediaStreamAudioDestinationNode` and played that stream through a hidden
element — but **Firefox registers no media session at all for a
MediaStream-backed element**, so it bought nothing while making the app's
only audible path a detour. Measured directly against Zen/Firefox on this
machine over MPRIS:

| hidden element plays | media session? |
| --- | --- |
| `srcObject` = engine's `MediaStream` (what shipped) | no |
| 60s of true digital silence | no |
| a real clip, digitally non-silent | **yes** |

- `apps/web/src/player/AudioEngine.ts` — master gain goes back to
  `ctx.destination`; `getMediaStream()` and the `MediaStreamAudio
  DestinationNode` are gone.
- `apps/web/src/player/mediaSession.ts` — owns a hidden looping "anchor"
  `<audio>` element playing a generated 15s WAV blob: a 20 Hz sine at
  ~-34 dBFS, inaudible in practice but far from silent digitally, which is
  what the browsers' audibility checks actually measure. Played and paused
  in lockstep with real playback — the OS reads playing-vs-paused off the
  element, not off `navigator.mediaSession.playbackState`, and the session
  survives the element being paused, which is what makes
  resume-from-headset work. `setStream()` is replaced by
  `createAnchorObjectUrl()`.
- `apps/web/src/player/PlayerContext.tsx` — drops the per-transition
  `setStream(engine.getMediaStream())` call.

Verified over MPRIS against the real module: play/pause/next/previous and
seek all reach the app, including a double-tap while paused. Known wart:
Firefox takes the track *length* from the element, so a now-playing
scrubber shows the anchor clip's 15s rather than the real position
(Chrome honors `setPositionState`). Display only; the transport controls
are correct.

## 2026-09-21 — library: hamburger menu + "mark as finished"

The library grid's per-card action row (always-visible generate/re-extract/
delete icon buttons) became a hamburger menu, with a new "mark as
finished" toggle added under it.

**Backend**
- `apps/api/app/schema.sql`, `app/db.py` — new `documents.finished` column
  (migration bump), independent of `reading_progress`/`position_sentence_id`
  so resuming playback later doesn't silently clear it.
- `app/models.py` — `Document.finished`, `DocumentSettingsUpdate.finished`.
- `app/routers/documents.py` — `finished` readable/writable via the
  existing `PATCH /api/docs/{id}/settings`.

**Frontend**
- `apps/web/src/api/types.ts` — `Document.finished`,
  `DocumentSettingsUpdate.finished`.
- `apps/web/src/components/icons.tsx` — new `IconMenu` (hamburger glyph).
- `apps/web/src/components/Library.tsx` — the old icon row is now a single
  hamburger button opening a dropdown: Generate/Stop in background,
  Re-extract text, **Mark as finished / unfinished** (new), Delete. Closes
  on outside click, Escape, or after picking an item.
  `ReadingProgressBar` shows a full "finished" bar whenever `doc.finished`
  is set, independent of the real reading-position fraction.
- `apps/web/src/styles.css` — `.library-item-menu`/`-menu-button`/
  `-menu-dropdown`/`-menu-item` replace the old `.library-item-actions`/
  `-generate`/`-reextract`/`-delete` rules; the menu sits as a sibling of
  `.library-item-cover-wrap` (not a child) so the dropdown isn't clipped
  by that element's `overflow: hidden`.
- Tests updated/added in `Library.test.tsx`, `App.test.tsx`,
  `store/reader.test.ts`.

Verified on `arch-server`: `tsc --noEmit` clean, 33 files / 429 frontend
tests passing.
