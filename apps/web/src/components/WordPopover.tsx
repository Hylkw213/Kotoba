/** The popup of a clicked word: its base form and reading, what it means here
 * and otherwise (`WordMeanings`), hearing it, how well it is known, saving it
 * with its sentence, a note. */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import * as api from "../api/learning";
import type { Lookup, SavedWord, SaidHere } from "../api/learning";
import { byMachine, isUnspaced, levelStep, sentencePlace } from "../lib/learning";
import { languageName } from "../lib/language";
import { useAsyncAction } from "../lib/useAsyncAction";
import { useVoicePreview } from "../lib/useVoicePreview";
import { usePlayer } from "../player/PlayerContext";
import { getSentenceMap } from "../player/playerRuntime";
import { useLearningStore, type OpenWord } from "../store/learning";
import { useReaderStore } from "../store/reader";
import {
  Button,
  ErrorText,
  Hint,
  IconButton,
  LevelTag,
  Popover,
  SegmentedControl,
  TextArea,
  TextButton,
  TextInput,
  useOutsidePress,
} from "../ui";
import { DictionaryOffer } from "./DictionaryOffer";
import { Characters, Entries, Examples, hereFirst, InSentence, shortDefinition, wordFacts } from "./WordMeanings";
import { BookmarkGlyph, IconPlay, IconSpeaker } from "../ui/icons";

/** Where a word begins and ends, corrected by hand (Chinese, Japanese). */
function WordEdges({ open, language, onDone }: { open: OpenWord; language: string; onDone: () => void }) {
  const [editing, setEditing] = useState(false);
  const tokens = useLearningStore((s) => s.words[open.chapterId]?.sentences[open.sentenceId]);
  const sentence = useReaderStore((s) => (s.text ? sentencePlace(s.text, open.sentenceId)?.text : undefined));
  const [value, setValue] = useState(open.surface);
  const save = useAsyncAction();
  if (!tokens || !sentence) return null;
  const i = tokens.findIndex((t) => t[0] === open.token[0]);
  const next = tokens[i + 1]?.[0] === open.token[1] ? tokens[i + 1] : undefined;

  const store = (parts: string[]) =>
    save.run(async () => {
      await api.setWordSplit(language, parts);
      useLearningStore.getState().reloadWords();
      onDone();
    });

  if (!editing) {
    return (
      <TextButton muted size="md" className="word-edges-open" onClick={() => setEditing(true)}>
        Not the right word?
      </TextButton>
    );
  }
  return (
    <div className="word-edges">
      {[...open.surface].length > 1 && (
        <>
          <Hint>Put a space where the word should be split:</Hint>
          <div className="word-edges-row">
            <TextInput size="sm" aria-label="Split the word" value={value} onChange={(e) => setValue(e.target.value)} />
            <Button
              size="sm"
              disabled={save.pending || !/\S\s+\S/.test(value) || value.replace(/\s/g, "") !== open.surface}
              onClick={() => void store(value.trim().split(/\s+/))}
            >
              Split
            </Button>
          </div>
        </>
      )}
      {next && (
        <Button size="sm" disabled={save.pending} onClick={() => void store([sentence.slice(open.token[0], next[1])])}>
          Join with “{sentence.slice(next[0], next[1])}”
        </Button>
      )}
      {save.error && <ErrorText>{save.error}</ErrorText>}
    </div>
  );
}

/** A capital says so, but not in German, where every noun has one. */
const maybeName = (word: string, language: string) => language !== "de" && word[0] !== word[0].toLowerCase();

export function WordPopover({ open }: { open: OpenWord }) {
  const language = useLearningStore((s) => s.language)!;
  const docId = useLearningStore((s) => s.docId);
  const status = useLearningStore((s) => (Object.hasOwn(s.statuses, open.lemma) ? s.statuses[open.lemma] : "new"));
  const match = useLearningStore((s) => s.matches.get(open.sentenceId));
  const machine = match !== undefined && byMachine(match);
  const readIn = useLearningStore((s) => s.text?.language);
  const text = useReaderStore((s) => s.text);
  const player = usePlayer();
  const preview = useVoicePreview();
  const anchor = useRef<HTMLSpanElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const [lookup, setLookup] = useState<Lookup | null>(null);
  const [saved, setSaved] = useState<SavedWord | null>(null);
  const [note, setNote] = useState("");
  /** undefined: still looking. */
  const [here, setHere] = useState<SaidHere | null | undefined>(undefined);
  const action = useAsyncAction();
  const [failed, setFailed] = useState(false);

  const load = useCallback(() => {
    setFailed(false);
    const { text } = useReaderStore.getState();
    const around = text ? sentencePlace(text, open.sentenceId)?.text : undefined;
    const place = {
      ...(open.token[3] ? { reading: open.token[3] } : {}),
      ...(around ? { before: around.slice(0, open.token[0]).slice(-20), after: around.slice(open.token[1]).slice(0, 20) } : {}),
    };
    api.lookUp(language, open.surface, open.lemma, place).then(
      (found) => {
        setLookup(found);
        setSaved(found.saved?.saved ? found.saved : null);
        setNote(found.saved?.note ?? "");
      },
      () => setFailed(true),
    );
  }, [language, open]);
  useEffect(load, [load]);

  const saveNote = () => {
    if (!saved || note.trim() === (saved.note ?? "")) return;
    setSaved({ ...saved, note: note.trim() });
    void action.run(async () => void (await api.putWord(language, open.lemma, { note: note.trim() || null })));
  };
  // However it closes: also with the browser's Back.
  const saveLast = useRef(saveNote);
  saveLast.current = saveNote;
  useEffect(() => () => saveLast.current(), []);
  const close = (resume = true) => {
    preview.stop();
    useLearningStore.getState().setOpenWord(null);
    if (resume && open.wasPlaying) player.play();
  };
  // A click on the text opens another word, or reads on from there (TextView).
  useOutsidePress(panel, true, (e) => {
    if (!(e.target as Element).closest?.(".reader-column .sentence")) close();
  });

  // Of the word in the text; one that was corrected just now has the api's.
  const mark = open.token[4] ?? lookup?.mark;
  const sentence = text ? sentencePlace(text, open.sentenceId)?.text.trim() : undefined;
  const found = lookup?.entries;
  const translation = match?.[2];
  const explainedIn = lookup?.dictionary?.language;
  useEffect(() => {
    if (!found || !translation || !readIn || !text) return;
    let gone = false;
    // A translation can be of a few sentences together.
    const between = isUnspaced(language) ? "" : " ";
    const parts = match[0].map((id) => sentencePlace(text, id)?.text ?? "");
    const at = match[0].indexOf(open.sentenceId);
    const own = parts[at] ?? "";
    api
      .findInTranslation({
        before: [...parts.slice(0, at), own.slice(0, open.token[0])].join(between),
        word: open.surface,
        after: [own.slice(open.token[1]), ...parts.slice(at + 1)].join(between),
        language,
        translation,
        translation_language: readIn,
        meanings: found.flatMap((e) => e.meanings).slice(0, 80),
        meanings_language: explainedIn ?? readIn,
      })
      .then(
        (r) => !gone && setHere(r),
        () => !gone && setHere(null),
      );
    return () => {
      gone = true;
    };
  }, [found, translation, match, readIn, explainedIn, text, language, open]);
  const entries = useMemo(() => hereFirst(found ?? [], here?.meaning ?? null), [found, here]);
  const reading = entries[0]?.reading ?? open.token[3] ?? entries[0]?.ipa;
  // At the start of a sentence every word has a capital, a name always.
  const isName = entries[0]?.kind === "name" || (!!lookup?.dictionary?.installed && !entries.length && maybeName(open.surface, language));
  const title = isName && open.surface.toLowerCase() === open.lemma.toLowerCase() ? open.surface : open.lemma;
  const facts = wordFacts(open, lookup, entries[0]);

  const save = () =>
    action.run(async () => {
      if (saved) {
        await api.putWord(language, open.lemma, { saved: false });
        setSaved(null);
        return;
      }
      const word = await api.putWord(language, open.lemma, {
        saved: true,
        ...(status === "new" ? { status: "learning" } : {}),
        surface: open.surface,
        reading: entries[0]?.reading ?? open.token[3],
        definition: shortDefinition(entries.length ? entries : (lookup?.parts ?? [])),
        document_id: docId,
        sentence_id: open.sentenceId,
        sentence: sentence ?? null,
        reference: match?.[2] || null,
      });
      setSaved(word);
    });

  return (
    <>
      <span ref={anchor} className="word-popover-anchor" style={{ left: open.at.x, top: open.at.y }} />
      <Popover ref={panel} anchor={anchor} className="word-popover" label={`The word ${open.lemma}`} onClose={() => close()}>
        <div className="word-popover-head">
          <span className="word-popover-word" lang={language}>
            {title}
          </span>
          {reading && reading !== title && <span className="word-popover-reading">{reading}</span>}
          {mark && mark !== "name" && <LevelTag step={levelStep(mark)}>{mark}</LevelTag>}
          {mark === "name" && <Hint as="span">Name</Hint>}
          <IconButton
            size="sm"
            label="Hear the word"
            title="Hear the word"
            aria-pressed={preview.playing === "word"}
            onClick={() => preview.toggle("word", [api.sayUrl(language, open.surface, docId)])}
          >
            <IconSpeaker />
          </IconButton>
          <span className="word-popover-spacer" />
          <Button size="sm" aria-pressed={!!saved} disabled={!lookup || action.pending} onClick={() => void save()}>
            <BookmarkGlyph filled={!!saved} width={12} height={12} /> {saved ? "Saved" : "Save"}
          </Button>
        </div>
        {facts.map((f) => (
          <Hint key={f} className="word-popover-fact">
            {f}
          </Hint>
        ))}

        <div className="word-popover-body">
          {failed && (
            <div className="word-popover-failed">
              <ErrorText role="alert">Couldn't look this word up.</ErrorText>
              <Button size="sm" onClick={load}>
                Try again
              </Button>
            </div>
          )}
          {!lookup && !failed && <Hint role="status">Looking it up…</Hint>}
          {lookup && (entries.length > 0 || lookup.phrases.length > 0) && (
            <div className="word-meanings">
              {lookup.phrases.length > 0 && (
                <>
                  <Hint>Here it is part of:</Hint>
                  <Entries entries={lookup.phrases} />
                  {entries.length > 0 && <Hint>By itself:</Hint>}
                </>
              )}
              {entries.length > 0 && <Entries key={here?.meaning} entries={entries} lemma={open.lemma} surface={open.surface} here={here?.meaning != null} />}
            </div>
          )}
          {lookup && entries.length === 0 && lookup.parts.length > 0 && (
            <>
              <Hint>Not in the dictionary as one word. Its parts:</Hint>
              <Entries entries={lookup.parts} />
            </>
          )}
          {lookup?.dictionary && !lookup.dictionary.installed && (
            <DictionaryOffer
              atOnce
              language={lookup.language}
              dictionary={lookup.dictionary}
              onInstalled={() => {
                load();
                // Where Chinese words begin and end comes from the dictionary.
                useLearningStore.getState().reloadWords();
              }}
            />
          )}
          {lookup && !lookup.dictionary && <Hint>There is no dictionary for {languageName(language)} in a language you read.</Hint>}
          {lookup?.dictionary?.installed && entries.length === 0 && lookup.parts.length === 0 && (
            <Hint>Not in the {languageName(language)}–{languageName(lookup.dictionary.language)} dictionary.{maybeName(open.surface, language) && " It may be a name."}</Hint>
          )}
          {lookup?.dictionary && lookup.wanted_language && (
            <Hint>
              Explained in {languageName(lookup.dictionary.language)}:{" "}
              {lookup.wanted_installed
                ? `the ${languageName(lookup.wanted_language)} dictionary doesn't have it.`
                : `there is no dictionary in ${languageName(lookup.wanted_language)} here.`}
            </Hint>
          )}

          {translation && (
            <InSentence here={here} translation={translation} machine={machine} explained={entries.length > 0} />
          )}
          {lookup && <Characters list={lookup.characters} language={language} />}
          {lookup && <Examples entries={entries} open={open} language={language} />}
          {isUnspaced(language) && <WordEdges open={open} language={language} onDone={() => close()} />}
          {saved && (
            <TextArea
              rows={2}
              className="word-popover-note"
              aria-label="Note"
              placeholder="Add a note (optional)"
              value={note}
              onChange={(e) => setNote(e.target.value)}
              onBlur={saveNote}
            />
          )}
          {preview.failed && <ErrorText>No voice here could read this. Look in Settings &gt; Voices for one that speaks {languageName(language)}.</ErrorText>}
          {action.error && <ErrorText>{action.error}</ErrorText>}

        </div>
        <div className="word-popover-foot">
          <SegmentedControl
            size="sm"
            label="How well you know it"
            value={status}
            options={[["new", "New"], ["learning", "Learning"], ["known", "Known"]]}
            onChange={(next) =>
              void action.run(async () => {
                await useLearningStore.getState().setStatus(open.lemma, next);
                if (next === "new") setSaved(null);
              })
            }
          />
          <Button
            size="sm"
            variant="primary"
            title="Or double-click the text"
            onClick={() => {
              close(false);
              useReaderStore.getState().setFollowingPlayback(true);
              // From the word itself: a sentence can be many lines long.
              const start = getSentenceMap().get(open.sentenceId)?.char_start;
              player.seekToSentence(open.sentenceId, start === undefined ? undefined : start + open.token[0]);
            }}
          >
            <IconPlay width={12} height={12} /> Read from here
          </Button>
        </div>
      </Popover>
    </>
  );
}
