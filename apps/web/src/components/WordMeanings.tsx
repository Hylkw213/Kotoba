/** What the popup of a word says about it: what it means in this sentence,
 * all its meanings, its characters, and sentences with it. */

import { useState, type ReactNode } from "react";
import type { Character, DictionaryEntry, Lookup, SaidHere, Sense } from "../api/learning";
import { clipAround, sentencePlace } from "../lib/learning";
import { useLearningStore, type OpenWord } from "../store/learning";
import { useReaderStore } from "../store/reader";
import { cx, Hint, SectionTitle, TextButton } from "../ui";

/** The first meanings, as they are saved with the word and put on a card. */
export function shortDefinition(entries: DictionaryEntry[]): string | null {
  const said = new Set<string>();
  const lines: string[] = [];
  // Of this word only: "era" is a form of ser before it is an age.
  for (const e of entries.filter((x) => x.word === entries[0].word).slice(0, 2)) {
    // "five" the number and "five" the noun are one line.
    const fresh = e.brief.filter((b) => !said.has(bare(b)));
    for (const b of fresh) said.add(bare(b));
    if (fresh.length) lines.push(fresh.join(", "));
  }
  return lines.length ? lines.join("\n") : null;
}
const bare = (meaning: string) => meaning.toLowerCase().replace(/^to /, "");

/** The entries with meaning `n` (counted through all of them) on top. */
export function hereFirst(entries: DictionaryEntry[], n: number | null): DictionaryEntry[] {
  let left = n ?? -1;
  const at = entries.findIndex((e) => (left < e.meanings.length ? left >= 0 : ((left -= e.meanings.length), false)));
  if (at < 0) return entries;
  const top = <T,>(list: T[]) => [list[left], ...list.filter((_, i) => i !== left)];
  const entry = entries[at];
  // "to put, place" is in front; none of it a second time.
  const meant = entry.short[left];
  const said = meant.toLowerCase().split(", ");
  const brief = [meant, ...entry.brief.filter((b) => !said.includes(b.toLowerCase().replace(/^to /, "")) && !said.includes(b.toLowerCase()) && !said.includes(`to ${b.toLowerCase()}`))];
  const first = { ...entry, brief: brief.slice(0, 4), short: top(entry.short), meanings: top(entry.meanings), ...(entry.senses?.[left] ? { senses: top(entry.senses) } : {}) };
  return [first, ...entries.filter((_, i) => i !== at)];
}

/** Short lines under the word: its form in the text and how else it is
 * written. */
export function wordFacts(open: OpenWord, lookup: Lookup | null, entry: DictionaryEntry | undefined): string[] {
  const form = lookup?.form ?? entry?.form;
  const inText = open.surface.toLowerCase() !== open.lemma.toLowerCase();
  const also = (entry?.also ?? []).filter((w) => w !== open.lemma && w !== open.surface);
  return [
    inText || form ? `In the text: ${open.surface}${form ? `, ${form}` : ""}` : null,
    also.length ? `Also written ${also.join("、")}` : null,
  ].filter((f) => f !== null);
}

/** A translation can be of a whole paragraph. */
const LONG = 220;

/** The sentence's translation, with the word that says it. `explained`: what
 * the word means is said already, by the dictionary. */
export function InSentence({ here, translation, machine, explained }: {
  here: SaidHere | null | undefined;
  translation: string;
  machine: boolean;
  explained: boolean;
}) {
  const [whole, setWhole] = useState(false);
  const start = here?.before.length ?? 0;
  const [before, word, after] = clipAround(here ? here.before + here.word + here.after : translation, start, start + (here?.word.length ?? 0), whole ? Infinity : LONG);
  return (
    <section className="word-here">
      <SectionTitle as="h4" size="label">
        In this sentence
      </SectionTitle>
      {here && !explained && (
        <p className={cx("word-here-word", !here.sure && "word-here-word--maybe")}>
          {here.word}
          {!here.sure && <Hint as="span"> probably</Hint>}
        </p>
      )}
      <p className="word-popover-translation">
        <bdi>
          {before}
          {word && <mark>{word}</mark>}
          {after}
        </bdi>
        {machine && <Hint as="span"> Machine translation</Hint>}
      </p>
      {translation.length > LONG && (
        <TextButton muted size="md" className="word-edges-open" aria-expanded={whole} onClick={() => setWhole(!whole)}>
          {whole ? "Less of it" : "Whole passage"}
        </TextButton>
      )}
    </section>
  );
}

function Meanings({ meanings, senses, here }: { meanings: string[]; senses?: Sense[]; here: boolean }) {
  return (
    <ol>
      {meanings.map((m, i) => (
        <li key={i} className={here && i === 0 ? "word-meaning--here" : undefined}>
          {m}
          {here && i === 0 && <span className="word-meaning-note"> · here</span>}
          {!!senses?.[i]?.notes?.length && <span className="word-meaning-note"> · {senses[i].notes!.join(", ")}</span>}
        </li>
      ))}
    </ol>
  );
}

/** "verb (ichidan), transitive"; a noun's gender. */
function kindOf(e: DictionaryEntry): string {
  const kind = e.kind
    ?.replace(/^(Ichidan|Godan) verb.*$/, (_, group: string) => `verb (${group.toLowerCase()})`)
    .replace(/^adjective.*$/, (k) => (/ending in/.test(k) ? "adjective" : k));
  return [kind, e.gender, e.senses?.[0]?.use].filter(Boolean).join(", ");
}

/** All there is to say of the words. `here`: the first meaning is the one of
 * this sentence. */
function AllMeanings({ entries, lemma, here }: { entries: DictionaryEntry[]; lemma?: string; here: boolean }) {
  return (
    <ul className="word-entries">
      {entries.map((e, i) => (
        <li key={i}>
          <span className="word-entry-head">
            {e.word !== lemma && <strong>{e.word}</strong>}
            {e.reading && (e.word !== lemma || i > 0) && <span>{e.reading}</span>}
            {kindOf(e) && <em>{kindOf(e)}</em>}
          </span>
          <Meanings meanings={e.meanings} senses={e.senses} here={here && i === 0} />
        </li>
      ))}
    </ul>
  );
}

const MOST_BRIEF = 3;

/** The entries worth a line: not a town that is called the same, nor
 * "historiar" when the text has "historia". */
function worthALine(entries: DictionaryEntry[], surface?: string): DictionaryEntry[] {
  const [first, ...rest] = entries;
  if (!first || surface === undefined) return entries;
  const itself = first.word.toLowerCase() === surface.toLowerCase();
  const more = rest.filter((e) => !["name", "character"].includes(e.kind ?? "") && (!itself || e.word === first.word));
  return [first, ...more].slice(0, MOST_BRIEF);
}

/** A line for each word: "history, story". The rest on request. `surface`:
 * the word as the text has it, when the entries are what it can be. `here`:
 * the first meaning is the one of this sentence. */
export function Entries({ entries, lemma, surface, here = false }: { entries: DictionaryEntry[]; lemma?: string; surface?: string; here?: boolean }) {
  const [all, setAll] = useState(false);
  const shown = worthALine(entries, surface);
  const more = shown.length < entries.length || shown.some((e) => e.meanings.length > 1 || e.meanings[0] !== e.brief.join(", "));
  return (
    <>
      {all ? (
        <AllMeanings entries={entries} lemma={lemma} here={here} />
      ) : (
        <ul className="word-briefs">
          {shown.map((e, i) => (
            <li key={i}>
              {e.word !== lemma && (
                <span className="word-brief-of">
                  {e.word}
                  {e.reading && ` ${e.reading}`}
                </span>
              )}
              <span className={cx("word-brief", i === 0 && surface !== undefined && "word-brief--first")}>
                {here && i === 0 ? (
                  <>
                    <b>{e.brief[0]}</b>
                    {e.brief.length > 1 && `, ${e.brief.slice(1).join(", ")}`}
                  </>
                ) : (
                  e.brief.join(", ")
                )}
              </span>
              {kindOf(e) && <span className="word-meaning-note">{kindOf(e)}</span>}
            </li>
          ))}
        </ul>
      )}
      {more && (
        <TextButton muted size="md" className="word-edges-open" aria-expanded={all} onClick={() => setAll(!all)}>
          {all ? "Fewer meanings" : "All meanings"}
        </TextButton>
      )}
    </>
  );
}

export function Characters({ list, language }: { list: Character[]; language: string }) {
  if (list.length === 0) return null;
  return (
    <section>
      <SectionTitle as="h4" size="label">
        {language === "ja" ? "Kanji" : "Characters"}
      </SectionTitle>
      <dl className="word-characters">
        {list.map((c) => (
          <div key={c.char} style={{ display: "contents" }}>
            <dt lang={language}>{c.char}</dt>
            <dd>
              {c.meanings.join(", ")}
              <Hint lang={language}>{[...c.sounds, ...c.native].join("、")}</Hint>
            </dd>
          </div>
        ))}
      </dl>
    </section>
  );
}

const MOST_EXAMPLES = 2;

/** Other sentences with the word: the dictionary's, and this chapter's. */
export function Examples({ entries, open, language }: { entries: DictionaryEntry[]; open: OpenWord; language: string }) {
  const words = useLearningStore((s) => s.words[open.chapterId]);
  const matches = useLearningStore((s) => s.matches);
  const text = useReaderStore((s) => s.text);
  const known = (entries[0]?.senses ?? [])
    .flatMap((s) => (s.example ? [s.example] : []))
    .filter(([said], i, all) => all.findIndex((x) => x[0] === said) === i)
    .slice(0, MOST_EXAMPLES);
  const nth = words?.lemmas.indexOf(open.lemma) ?? -1;
  const chapter: [ReactNode, string][] =
    !words || !text || nth < 0
      ? []
      : Object.entries(words.sentences)
          .filter(([id, tokens]) => id !== open.sentenceId && tokens.some((t) => t[2] === nth))
          .map(([id, tokens]) => ({ id, said: sentencePlace(text, id)?.text ?? "", at: tokens.find((t) => t[2] === nth)! }))
          // The short ones say most at a glance.
          .sort((a, b) => a.said.length - b.said.length)
          .slice(0, MOST_EXAMPLES)
          .map(({ id, said, at }) => {
            const [before, word, after] = clipAround(said, at[0], at[1]);
            const whole = !before.startsWith("…") && !after.endsWith("…");
            return [<>{before}<b>{word}</b>{after}</>, whole ? (matches.get(id)?.[2] ?? "") : ""];
          });
  const list = (title: string, items: [ReactNode, string][]) =>
    items.length > 0 && (
      <section>
        <SectionTitle as="h4" size="label">
          {title}
        </SectionTitle>
        <ul className="word-examples">
          {items.map(([said, means], i) => (
            <li key={i}>
              <span lang={language} dir="auto">{said}</span>
              {means && <Hint><bdi>{means}</bdi></Hint>}
            </li>
          ))}
        </ul>
      </section>
    );
  return (
    <>
      {list("Examples", known)}
      {list("Also in this chapter", chapter)}
    </>
  );
}
