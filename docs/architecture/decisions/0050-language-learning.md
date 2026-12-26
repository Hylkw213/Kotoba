# 50. Language learning: a book with its translation, matched on the computer

Date: 2026-12-23

## Status

Accepted

## Summary

Kotoba is now also a reader for learning a language. A book can have a
reference text next to it: another edition, matched sentence by sentence with
sentence embeddings, or a machine translation. Words are looked up in offline
dictionaries and saved. Everything runs on the user's computer.

## Context

Kotoba already splits a book into sentences with ids, times every spoken word
and speaks many languages. What was missing for a learner is a translation to
read along with, and words that can be looked up and kept (#325). PRODUCT.md
says "listening first", so the tools have to stay out of the way of someone
who only listens. "Nothing leaves the machine" also holds here: no online
translator or dictionary.

## Decision

- **Matching with LaBSE and our own aligner.** The int8 ONNX export of LaBSE
  (485 MB) runs on ONNX Runtime, which the app already has. The aligner
  (`services/learning/align.py`) first finds sure pairs across the whole
  books. Those also show which chapters belong together. Then it fills in the
  sentences between them, with 1-n, n-1 and "no counterpart". Numbers that
  stand alone ("CHAP. II.", "3.") are matched last, and what is left between
  two matches is given to its neighbour or to each other. Bertalign and
  Lingtrain bring PyTorch models and dependencies we don't want.
- **Long sentences are matched in parts.** Over 160 characters (64 in Chinese
  and Japanese) textpipe cuts a sentence at its commas, semicolons and dashes
  into `Sentence`s of about 110, all but the first marked `continues`
  (`sentence_parts.py`), for every book: highlight, click, repeat and match all
  work per sentence already. The chunker joins them again, so audio and its
  cache don't change. On four pairs of books 97 to 99% of the parts landed in
  the match their whole sentence had. Machine translation gets the whole
  sentence (a part ending in a comma made it invent an ending), and its
  answer is shared out over the parts.
- **Corrections are kept apart** from the result (`book_references`), as
  chapters and sentences fixed by hand, and put back after every new match.
- **`reference.json` holds the reference text itself**, not only ids. A
  reader needs no second book, so the phone has the translation offline from
  one file.
- **Machine translation as the second choice**, with MADLAD-400 3B on
  CTranslate2 (3 GB, Apache-2.0): one model for every pair. OPUS-MT needs a
  model for each pair, and NLLB's licence forbids commercial use, which the
  AGPL doesn't. It starts where the reader is, and is always called a machine
  translation.
- **One heavy job at a time, in a process of its own**
  (`services/learning/worker.py`), so its memory comes back and it can be
  stopped halfway.
- **Words are found on the api side**: a rule for languages with spaces and
  simplemma for base forms, jieba and pypinyin for Chinese, fugashi with
  UniDic for Japanese. The desktop, the phone, the counts per book and the
  Anki export then all agree on what a word is. Splits the user corrects are
  stored per language.
- **Chinese words are the dictionary's words.** jieba counts simplified text
  only. In traditional text it guessed: 31 to 42% of the words in three
  classics were in no dictionary. It now splits with CC-CEDICT's words, each
  as common as its simplified twin, and doesn't guess, so practically every
  word can be looked up. A foreign or personal name falls apart into its
  characters when CC-CEDICT hasn't got it. Until the dictionary is
  downloaded it still guesses. Japanese words written the same are told apart
  by what MeCab makes of the sentence.
- **Dictionaries per pair of languages**, downloaded when first needed and
  converted to one SQLite format: CC-CEDICT, JMdict, WikDict, and kaikki.org
  into English for every other language.
  Without one in a language the user reads, English is used and the app says
  so. kaikki.org also lists the forms of each word: a clicked word is looked
  up as the form it is, and in Korean and Turkish its base form comes from
  there too. Of words written the same, the one with the most meanings comes
  first, as a guess at the most common one. WikDict is a tenth of the size,
  but it explained "correr" as "drive" and "mirar" as "face", and every
  book in the big languages had words it lacked. Finnish possessives are cut
  off in code: they were five sixths of a 1.5 GB dictionary.
- **A word is what the dictionary calls one.** MeCab cuts ほしぶどう (raisins)
  into "dried" and "grape"; pieces that JMdict has together are joined again
  (`tokens._compounds`), but not particles, which are too easily another word.
  A compound that a dictionary lacks is explained by its two halves
  (`dictionary.halves`).
- **The meaning a word has here comes from the translation**
  (`services/learning/in_sentence.py`). The matcher's sixth layer says which
  word of the matched sentence is the same one; that is right about nine times
  in ten. When the dictionary has that word among the meanings too, it is
  nearly always right, so only then the popup calls it certain. The rest are
  "probably" or left out. The same matches light up in both columns for the word
  under the mouse, asked for one sentence at a time
  (`components/useMatchingWords.ts`). Not for the word being read: with another
  word order the highlight jumps all over the translation. LaBSE stays loaded in the api for three minutes after
  the last word (600 MB). Without it a dictionary's word that is in the
  sentence once is taken. No language model writes explanations: it would have
  to run on the GPU next to the voice.
- **JLPT levels come from a small file in the app** (`app/jlpt_words.txt`, 270
  kB, made by `scripts/gen_jlpt_words.py`): Jonathan Waller's lists, tied to
  JMdict's entries by yomitan-jlpt-vocab, with JMdict's other spellings. It
  works before the dictionary is downloaded. A word is found by how it is
  written and how it is read. For a word in kana MeCab says which one is
  meant. Particles, endings, prefixes, suffixes, numbers and a verb after て
  get no level. The mark ("N3", or "name") is a fifth field of a word, left
  out when there is none, so an older phone app still reads the answer. HSK
  for Chinese would be a second file in `levels.py`.
- **The word under the mouse is lit with the CSS Highlight API**, not with an
  element per word: books have paragraphs of thousands of words.
- **A word is known by (language, base form)**, in a table of its own and not
  as a bookmark: its status holds in every book.
- **Review is an Anki export**, with the sentence audio. No flashcards of our
  own.
- **Only for books added to Learning** (`documents.learning`): it changes what
  a click in the text does, so the book's language alone doesn't start it.
  Learning is a collection in the library that is there by itself while it has
  books, and follows that one flag. The flag alone decides how a book opens,
  from everywhere and on the phone; the reader has a switch for it. First it
  was a page of its own, and only a book opened from there had its translation:
  books were then in two places, and **Continue** opened them without it. The languages being learned are those of
  these books, not a setting. Taking a book out keeps its translation.
- **Kokoro speaks Chinese and Japanese** with word timings of our own
  (`engines/kokoro/cjk.py`), since `misaki` gives none for them. Text without
  spaces is cut and joined by its own rules in textpipe.
- **The pace stops between words instead of only slowing the voice.** Studies
  of listening in a second language find that short pauses help, and that slower
  speech helps less or not at all (Sugai, Yamane and Kanzaki 2016). The player
  pauses the same audio at the word times (`player/pacing.ts`), so no audio is
  made for it. A stop falls only where a word of the reader ends, and a particle
  or a word too short to hear stays with its neighbour. Where exactly to
  cut comes from the sound itself (`services/word_stops.py`). With guessed times it
  doesn't stop. The pace is kept per language and sets the speed of its books.
- **Listening modes step in at the end of a sentence** and pause the player
  while the app still shows "playing", so Pause, the lock screen and the
  sleep timer work as always. The desktop and the phone have the same modes.

## Consequences

- Measured share of sentences with a counterpart: *A Tale of Two Cities*
  Spanish-English 97%, *Alice* Japanese-English 85%, three classical Chinese
  texts with English 96 to 98%, *Oliver Twist* Dutch-Spanish 73% (a free
  translation). This counts matches, it doesn't say they are right. For the
  *Analects*, whose editions both number their sections, 93% of the matched
  sentences landed in the right section.
- Every Chinese full stop, question or exclamation mark ends a sentence, and
  every Japanese full stop outside a quotation: the splitting model left whole
  passages in one, too much to follow beside a translation.
- The runtime grows with the Chinese and Japanese packages. The two models
  and the dictionaries are only downloaded when used.
- Kokoro's voices for Chinese and Japanese are weak by its own grades (D and
  C). Zonos 3 and VoxCPM2 speak both too, so their voices are listed as for
  any language. Kokoro stays the default: it is about three times as fast on
  the CPU, and a recognizer heard little difference. No native speaker has
  compared them.
- The aligner compares Chinese and Japanese by character and joins the times
  into words. Checks on a take's length count such a character as 2.5 letters
  (`spoken_length`).
  `Kokoro-82M-v1.1-zh` would be a better Chinese voice, but is a second model.
- On the phone, looking up a word needs the computer. The translation and
  the pauses don't.
- The phone's listening modes need word timings, so they aren't there for an
  M4B or MP3 file.
- Exporting bilingual audio to a file is left for later.
