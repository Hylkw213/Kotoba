/** The translation button in the reader's top bar and its popover: how the
 * reference text is shown, what a click on a word does, and the listening
 * modes. On top the switch that makes it a book to learn with, or a normal
 * one; a normal book has the button only when it is in a language the user
 * doesn't read and a voice speaks. */

import type { ReactNode } from "react";
import { hasLevels, hasReadings, languagesRead, LEVELS, levelStep, newWords } from "../lib/learning";
import { languageName, primaryLanguage } from "../lib/language";
import * as api from "../api/learning";
import { currentPace, useLearningStore, type LearningLayout, type LearningPrefs, type PauseAfter } from "../store/learning";
import { useReaderStore } from "../store/reader";
import { Button, ErrorText, Hint, IconButton, LevelTag, Popover, SegmentedControl, Select, Switch, useDropdown } from "../ui";
import { IconTranslation } from "../ui/icons";
import { useAsyncAction } from "../lib/useAsyncAction";
import { PACES } from "../player/pacing";
import { referenceStatusText } from "../lib/referenceStatus";
import { useSpeakable } from "../lib/useSpeakable";
import { PaceChoice } from "./PaceChoice";

function Row({ label, htmlFor, children }: { label: string; htmlFor?: string; children: ReactNode }) {
  return (
    <div className="reading-settings-row">
      {htmlFor ? (
        <label className="reading-settings-label" htmlFor={htmlFor}>
          {label}
        </label>
      ) : (
        <span className="reading-settings-label">{label}</span>
      )}
      {children}
    </div>
  );
}

/** Normal book or one to learn with: the same as adding it to the Learning
 * collection and taking it out. */
function LearningSwitch({ docId, language, on }: { docId: string; language: string; on: boolean }) {
  const change = useAsyncAction();
  return (
    <>
      <Row label={`Learn ${languageName(language)} with this book`} htmlFor="learning-on">
        <Switch
          id="learning-on"
          checked={on}
          disabled={change.pending}
          onChange={(learning) => void change.run(() => useReaderStore.getState().updateDocumentSettingsById(docId, { learning }))}
        />
      </Row>
      {!on && <Hint>With a translation, looking up words and a slower pace.</Hint>}
      {change.error && <ErrorText>{change.error}</ErrorText>}
    </>
  );
}

export function LearningMenu({ pages = false }: { pages?: boolean }) {
  const doc = useReaderStore((s) => s.currentDoc);
  const read = useReaderStore((s) => s.settings?.languages_read);
  const speakable = useSpeakable();
  const own = primaryLanguage(doc?.language);
  if (!doc || !own) return null;
  if (!doc.learning && (!speakable.has(own) || languagesRead(read).includes(own))) return null;
  return <LearningButton pages={pages} on={doc.learning} bookId={doc.id} bookLanguage={own} />;
}

function LearningButton({ pages, on, bookId, bookLanguage }: { pages: boolean; on: boolean; bookId: string; bookLanguage: string }) {
  const menu = useDropdown<HTMLDivElement>();
  const docId = useLearningStore((s) => s.docId);
  const language = useLearningStore((s) => s.language);
  const reference = useLearningStore((s) => s.reference);
  const hasText = useLearningStore((s) => s.text !== null);
  const prefs = useLearningStore((s) => s.prefs);
  const setPrefs = useLearningStore((s) => s.setPrefs);
  const loop = useLearningStore((s) => s.loop);
  const chapterId = useReaderStore((s) => s.currentChapterId);
  const words = useLearningStore((s) => (chapterId ? s.words[chapterId] : null));
  const statuses = useLearningStore((s) => s.statuses);
  const own = useLearningStore((s) => PACES[currentPace(s)].after);
  const known = useAsyncAction();

  const toggle = (key: "lookUp" | "matchWords" | "colours" | "readings" | "levels" | "bilingual", label: string) => (
    <Row label={label} htmlFor={`learning-${key}`}>
      <Switch id={`learning-${key}`} checked={prefs[key]} onChange={(on) => setPrefs({ [key]: on } as Partial<LearningPrefs>)} />
    </Row>
  );
  const fresh = words ? newWords(words, statuses) : [];

  return (
    <div className="chapters-menu" ref={menu.wrapRef}>
      <IconButton
        ref={menu.triggerRef}
        className="reader-icon-button learning-button"
        label="Language learning"
        title="Translation, words and listening modes"
        aria-haspopup="dialog"
        aria-expanded={menu.open}
        onClick={menu.toggle}
      >
        <IconTranslation />
      </IconButton>
      {menu.open && (
        <Popover className="chapters-menu-popover reading-settings learning-menu" label="Language learning" onClose={menu.close}>
          <LearningSwitch docId={bookId} language={bookLanguage} on={on} />
          {on && language && docId && (
          <>
          <hr />
          {!pages && hasText && (
            <Row label="Translation">
              <SegmentedControl<LearningLayout>
                size="sm"
                label="Translation"
                value={prefs.layout}
                options={[
                  { value: "off", label: "Off" },
                  { value: "beside", label: "Beside", title: "In a second column" },
                  { value: "under", label: "Under", title: "Under each sentence" },
                  { value: "tap", label: "On tap", title: "Hidden until you press the button behind a sentence" },
                ]}
                onChange={(layout) => setPrefs({ layout })}
              />
            </Row>
          )}
          <div className="learning-menu-reference">
            <Hint>
              {reference ? referenceStatusText(reference) : `Read this ${languageName(language)} book with its translation beside it.`}
            </Hint>
            <Button
              size="sm"
              onClick={() => {
                menu.close(false);
                useLearningStore.getState().setDialog({ kind: "edition", docId });
              }}
            >
              {reference ? "Change…" : "Add translation…"}
            </Button>
          </div>
          {!pages && (
            <>
              <hr />
              {toggle("lookUp", "Click a word to look it up")}
              {prefs.lookUp && <Hint>The first click starts reading there. After that, use ▶ beside a line, or double-click.</Hint>}
              {hasText && prefs.layout !== "off" && toggle("matchWords", "Show the same word in the translation")}
              {toggle("colours", "Colour new and learning words")}
              {hasReadings(language) && toggle("readings", language === "zh" ? "Pinyin above words" : "Furigana above words")}
              {hasLevels(language) && toggle("levels", "JLPT level under words")}
              {hasLevels(language) && prefs.levels && (
                <div className="learning-menu-levels">
                  <Hint as="span">Easy</Hint>
                  {LEVELS.map((level) => (
                    <LevelTag key={level} step={levelStep(level)}>
                      {level}
                    </LevelTag>
                  ))}
                  <Hint as="span">Hard</Hint>
                  <span className="word-name learning-menu-name">Name</span>
                </div>
              )}
              {prefs.colours && fresh.length > 0 && (
                <Row label={`${fresh.length} new ${fresh.length === 1 ? "word" : "words"} in this chapter`}>
                  <Button size="sm" disabled={known.pending} onClick={() => known.run(async () => void (await api.markKnown(language, fresh)))}>
                    I know them all
                  </Button>
                </Row>
              )}
              {known.error && <ErrorText>{known.error}</ErrorText>}
            </>
          )}
          <hr />
          <PaceChoice />
          <Row label="Pause after a sentence" htmlFor="learning-pause">
            <Select
              id="learning-pause"
              size="sm"
              value={!own && prefs.pauseAfter === "none" ? "off" : prefs.pauseAfter}
              onChange={(e) => setPrefs({ pauseAfter: e.target.value as PauseAfter })}
            >
              <option value="off">{own ? `${own} s (the pace)` : "Off"}</option>
              {own && <option value="none">Off</option>}
              <option value="2">2 seconds</option>
              <option value="5">5 seconds</option>
              <option value="length">As long as the sentence</option>
              <option value="wait">Until I press Play</option>
            </Select>
          </Row>
          <Row label="Say each sentence">
            <SegmentedControl<LearningPrefs["repeat"]>
              size="sm"
              label="Say each sentence"
              value={prefs.repeat}
              options={[["1", "1×"], ["2", "2×"], ["3", "3×"], ["5", "5×"]]}
              onChange={(repeat) => setPrefs({ repeat })}
            />
          </Row>
          {hasText && toggle("bilingual", "Read the translation out loud too")}
          <Row label={loop ? "Repeating a part" : "Repeat a part"}>
            {loop ? (
              <Button size="sm" onClick={() => useLearningStore.getState().setLoop(null)}>
                Stop repeating
              </Button>
            ) : (
              <Hint as="span">Select text, right-click</Hint>
            )}
          </Row>
          </>
          )}
        </Popover>
      )}
    </div>
  );
}
