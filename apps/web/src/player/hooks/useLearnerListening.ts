/** Runs the listening modes of `learnerListening.ts` and the paces of
 * `pacing.ts` on the player. */

import { useEffect } from "react";
import { MOST_SAID, sayUrl } from "../../api/learning";
import type { Chunk } from "../../api/types";
import { decodedChunks, useAudioStore } from "../../store/audio";
import { currentPace, useLearningStore } from "../../store/learning";
import { useReaderStore } from "../../store/reader";
import { computeHighlight } from "../Highlighter";
import { LAST_STEP_IN_S, pauseSeconds, sentenceEndS, stepsAfter, STEP_IN_S, type ListeningPrefs } from "../learnerListening";
import { exactTimes, NO_STOPS_SPEED, PACES, stopsIn, TURTLE, waitAt, type Stop, type Stops } from "../pacing";
import { pause, seekToChunkOffset } from "../playerActions";
import { getChunks, getSentenceMap, type PlayerRuntime } from "../playerRuntime";
import { wantStops } from "../stopTimes";
import { chunkForSentence, offsetForSentenceInChunk, orderedSentenceIds, sentenceRangesForChunk } from "../textIndex";

const TICK_MS = 50;
/** More than a late timer at double speed, less than a word. */
const NEAR_S = 0.25;
const STRAYED_TICKS = 10;

function currentPrefs(): ListeningPrefs {
  const { prefs, language, paces } = useLearningStore.getState();
  if (!language) return { pauseAfter: null, repeat: 1, bilingual: false };
  const { pauseAfter, repeat, bilingual } = prefs;
  return {
    pauseAfter: pauseAfter === "none" ? null : pauseAfter === "off" ? PACES[currentPace({ language, paces })].after : pauseAfter === "wait" || pauseAfter === "length" ? pauseAfter : Number(pauseAfter),
    repeat: Number(repeat),
    bilingual,
  };
}

/** The translation read after `sentenceId`, or null: only after the last of
 * the sentences that were matched together. */
function translationAfter(sentenceId: string): { url: string } | null {
  const { matches, text } = useLearningStore.getState();
  const m = matches.get(sentenceId);
  if (!text || !m?.[2] || m[2].length > MOST_SAID || m[0][m[0].length - 1] !== sentenceId) return null;
  return { url: sayUrl(text.language, m[2]) };
}

function goTo(rt: PlayerRuntime, sentenceId: string): void {
  const chunk = chunkForSentence(getChunks(), sentenceId);
  const s = getSentenceMap().get(sentenceId);
  if (!chunk || !s) return;
  const range = { id: sentenceId, charStart: s.char_start, charEnd: s.char_end };
  seekToChunkOffset(rt, chunk.id, offsetForSentenceInChunk(chunk, range, decodedChunks.get(chunk.id)?.words), sentenceId);
}

/** Where the reader's words end in a chunk of a text without spaces. */
function wordEnds(chunk: Chunk): Set<number> | null {
  const { words, language } = useLearningStore.getState();
  const found = Object.values(words).find((w) => w && chunk.sentence_ids.some((id) => w.sentences[id]));
  if (!found || !(language?.startsWith("ja") || language?.startsWith("zh"))) return null;
  const ends = new Set<number>();
  for (const id of chunk.sentence_ids) {
    const s = getSentenceMap().get(id);
    for (const token of s ? (found.sentences[id] ?? []) : []) ends.add(s!.char_start + token[1] - chunk.char_start);
  }
  return ends;
}

/** What the pace asks inside a sentence; `speed` is what to play at. */
interface Within {
  stops: Stops;
  speed: number;
}

export function useLearnerListening(rt: PlayerRuntime): void {
  // Choosing a pace sets the speed of the language's books, each when it is
  // opened. The user can move it after that.
  const pace = useLearningStore(currentPace);
  const chosen = useLearningStore((s) => !!s.language && s.language in s.paces.languages);
  const learningId = useLearningStore((s) => (s.language ? s.docId : null));
  const setFor = useLearningStore((s) => (s.docId ? s.paces.books[s.docId] : undefined));
  const openId = useReaderStore((s) => s.currentDoc?.id ?? null);
  useEffect(() => {
    if (!chosen || !learningId || learningId !== openId || setFor === pace) return;
    const speed = useReaderStore.getState().currentDoc?.speed || 1;
    useLearningStore.getState().paceSet(learningId, pace, speed);
    if (speed !== PACES[pace].speed) {
      void useReaderStore.getState().updateSettings({ speed: PACES[pace].speed });
    }
  }, [chosen, learningId, openId, pace, setFor]);

  // A normal book again: at its own speed again, unless the user
  // moved it.
  const plainId = useLearningStore((s) => (s.language ? null : s.docId));
  useEffect(() => {
    const before = plainId ? useLearningStore.getState().paces.before[plainId] : undefined;
    if (!plainId || plainId !== openId || !before) return;
    useLearningStore.getState().paceGone(plainId);
    if (useReaderStore.getState().currentDoc?.speed === before.set && before.was !== before.set) {
      void useReaderStore.getState().updateSettings({ speed: before.was });
    }
  }, [plainId, openId]);

  useEffect(() => {
    let sentenceId: string | null = null;
    let times = 1;
    /** Off after stepping in, on again once the playhead is before the end. */
    let armed = false;
    /** The words of this sentence were said one by one already; now whole. */
    let spelled = false;
    let turtle = useLearningStore.getState().turtle;
    /** The turtle's sentence was reached; how often another was read before. */
    let begun = false;
    let strayed = 0;
    let moves = rt.moves;
    /** Set during a silence or a translation: the settings were changed. */
    let changed: (() => void) | null = null;
    /** The last stop made, and the one being waited for (chunk seconds). */
    let lastStop = -1;
    let nextStop: number | null = null;
    /** The engine whose speed was changed here. */
    let slowed: unknown = null;
    let known: { words: unknown; read: unknown; key: string; stops: Stop[] } = { words: null, read: null, key: "", stops: [] };
    const clips = new Map<string, Promise<string | null>>();

    /** The clip as an object URL; made while the sentence itself is read. */
    const clip = (url: string) => {
      let c = clips.get(url);
      if (!c) {
        c = fetch(url)
          .then(async (r) => {
            if (r.ok) return URL.createObjectURL(await r.blob());
            const detail = ((await r.json().catch(() => null)) as { detail?: string } | null)?.detail;
            useLearningStore.getState().setPrefs({ bilingual: false });
            useReaderStore.getState().setNotice(`The translation can't be read out loud: ${detail ?? r.statusText}.`);
            return null;
          })
          .catch(() => {
            clips.delete(url); // no connection: the next time, again
            return null;
          });
        clips.set(url, c);
        for (const old of [...clips.keys()].slice(0, Math.max(0, clips.size - 4))) {
          void clips.get(old)?.then((u) => u && URL.revokeObjectURL(u));
          clips.delete(old);
        }
      }
      return c;
    };

    /** Waits, unless the gap is ended in the meantime (Pause, a seek). */
    const during = (gap: { cancel: () => void; over: boolean }, start: (done: () => void) => () => void) =>
      new Promise<void>((resolve) => {
        const stop = start(() => resolve());
        gap.cancel = () => {
          gap.over = true;
          stop();
          resolve();
        };
      }).finally(() => {
        changed = null;
      });

    /** A seek of our own: not the user going somewhere. */
    const jump = (id: string) => {
      goTo(rt, id);
      moves = rt.moves;
    };

    const bookSpeed = () => useReaderStore.getState().currentDoc?.speed || 1;
    const playAt = (rate: number) => {
      slowed = rt.engine;
      // Asked, not remembered: changing the book's speed sets it, too.
      if (rt.engine?.playbackRate !== rate) rt.engine?.setPlaybackRate(rate);
    };

    function within(exact: boolean): Within {
      const state = useLearningStore.getState();
      if (state.turtle) return exact ? TURTLE[state.turtle.how] : { stops: null, speed: NO_STOPS_SPEED };
      const { stops, rate } = PACES[state.language ? currentPace(state) : "normal"];
      if (!stops || (stops === "words" && spelled)) return { stops: null, speed: bookSpeed() };
      if (!exact) return { stops: null, speed: stops === "words" ? bookSpeed() * NO_STOPS_SPEED : bookSpeed() };
      return { stops, speed: bookSpeed() * rate };
    }

    /** A stop between two words: quiet from exactly `at` on. */
    async function breathe(chunkId: string, stop: Stop, waitS: number) {
      if (!rt.engine) return;
      const gap = { cancel: () => {}, over: false };
      rt.gap = gap;
      rt.engine.pause();
      rt.engine.seekToChunk(chunkId, stop.at); // the pause can come a bit late
      await during(gap, (done) => {
        const t = setTimeout(done, waitS * 1000);
        return () => clearTimeout(t);
      });
      if (gap.over) return;
      rt.gap = null;
      rt.engine?.play();
    }

    /** The end of a sentence that was said in pieces. */
    function afterPieces(id: string): boolean {
      const { turtle: slow, setTurtle } = useLearningStore.getState();
      if (slow?.sentenceId === id) {
        setTurtle(null);
        turtle = null;
        // Heard often enough: on with the next one, whatever the modes.
        spelled = true;
        times = Math.max(times, currentPrefs().repeat);
        playAt(bookSpeed());
        if (slow.pauseAfter) {
          pause(rt);
          rt.resume = { kind: "moved" };
        }
        return slow.pauseAfter;
      }
      if (spelled || PACES[currentPace(useLearningStore.getState())].stops !== "words") return false;
      spelled = true;
      lastStop = -1;
      playAt(bookSpeed());
      const gap = { cancel: () => {}, over: false };
      rt.gap = gap;
      rt.engine?.pause();
      jump(id); // already: Pause can come in between
      void during(gap, (done) => {
        const t = setTimeout(done, 700);
        return () => clearTimeout(t);
      }).then(() => {
        if (gap.over) return;
        rt.gap = null;
        rt.engine?.play();
      });
      return true;
    }

    async function stepIn(id: string, lengthS: number) {
      const translation = translationAfter(id);
      const back = (to: string) => {
        if (times < repeat) times += 1;
        else {
          // The repeated part from its start, as if for the first time.
          times = 1;
          spelled = false;
          lastStop = -1;
        }
        jump(to);
      };
      const prefs = currentPrefs();
      const { repeat } = prefs;
      const steps = stepsAfter(id, times, lengthS, prefs, {
        hasTranslation: translation !== null,
        loop: useLearningStore.getState().loop,
      });
      if (steps.length === 0 || !rt.engine) return;
      if (steps[0].kind === "seek" && steps.length === 1) {
        back(steps[0].sentenceId);
        return;
      }
      const gap = { cancel: () => {}, over: false };
      rt.gap = gap;
      rt.engine.pause();
      for (const step of steps) {
        if (gap.over) return;
        if (step.kind === "say" && translation) {
          let made: string | null = null;
          // Making it can take a while: Pause, a seek or another choice end it.
          await during(gap, (done) => {
            void clip(translation.url).then((u) => {
              made = u;
              done();
            });
            changed = () => {
              if (!currentPrefs().bilingual) done();
            };
            return () => {};
          });
          if (gap.over) return;
          const url = made as string | null;
          if (url && currentPrefs().bilingual) {
            await during(gap, (done) => {
              const el = new Audio(url);
              el.volume = useAudioStore.getState().volume;
              el.onended = el.onerror = done;
              el.play().catch(done);
              changed = () => {
                if (currentPrefs().bilingual) return;
                el.pause();
                done();
              };
              return () => el.pause();
            });
          }
        } else if (step.kind === "pause") {
          const from = Date.now();
          await during(gap, (done) => {
            let t: ReturnType<typeof setTimeout>;
            // Another choice counts for this silence already.
            const plan = () => {
              clearTimeout(t);
              const { pauseAfter } = currentPrefs();
              if (pauseAfter === "wait") {
                pause(rt);
                rt.resume = { kind: "moved" };
              } else t = setTimeout(done, Math.max(0, pauseSeconds(pauseAfter, lengthS) * 1000 - (Date.now() - from)));
            };
            changed = plan;
            t = setTimeout(done, step.seconds * 1000);
            return () => clearTimeout(t);
          });
        } else if (step.kind === "seek") {
          back(step.sentenceId);
        } else if (step.kind === "wait") {
          pause(rt);
          rt.resume = { kind: "moved" }; // the wait is no reason to rewind
          return;
        }
      }
      if (gap.over) return;
      rt.gap = null;
      rt.engine?.play();
    }

    /** The turtle was pressed, or is done: nothing of the time before it may
     * still happen, and its speed is on before its first sound. */
    const turtleChanged = (now: typeof turtle) => {
      if (now === turtle) return;
      turtle = now;
      begun = armed = false;
      strayed = 0;
      lastStop = -1;
      nextStop = null;
      const chunk = now && chunkForSentence(getChunks(), now.sentenceId);
      const audio = chunk && decodedChunks.get(chunk.id);
      if (now) playAt(within(!audio || exactTimes(audio.timingSource)).speed);
    };

    /** Whether the voice got to `at`, as was expected a moment ago. Not when
     * the user went back or elsewhere in between. */
    const reached = (engine: PlayerRuntime["engine"], chunkId: string, at: number, durationS = Infinity) => {
      if (!engine || engine !== rt.engine || engine.getState() !== "playing" || rt.gap) return false;
      const pos = engine.currentPosition();
      if (!pos) return false;
      if (pos.chunkId === chunkId) return Math.abs(pos.offsetS - at) < NEAR_S;
      // A late timer at the end of a part: just into the next one.
      const chunks = getChunks();
      const next = chunks[chunks.findIndex((c) => c.id === chunkId) + 1];
      return pos.chunkId === next?.id && durationS - at + pos.offsetS < NEAR_S;
    };

    const tick = () => {
      const prefs = currentPrefs();
      const state = useLearningStore.getState();
      const { loop } = state;
      turtleChanged(state.turtle);
      const pieces = turtle !== null || (state.language !== null && PACES[currentPace(state)].stops !== null);
      if (!pieces && slowed && slowed === rt.engine) {
        playAt(bookSpeed());
        slowed = null;
      }
      if (!pieces && prefs.pauseAfter === null && prefs.repeat < 2 && !prefs.bilingual && !loop) return;
      const engine = rt.engine;
      if (!engine || rt.gap || engine.getState() !== "playing") return;
      const pos = engine.currentPosition();
      const chunk = pos && getChunks().find((c) => c.id === pos.chunkId);
      const audio = chunk && decodedChunks.get(chunk.id);
      if (!pos || !chunk || !audio) return;
      if (pieces) void wantStops(chunk.id);
      const ranges = sentenceRangesForChunk(chunk, getSentenceMap());
      const { sentenceId: here } = computeHighlight({
        chunk: { id: chunk.id, charStart: chunk.char_start },
        offsetS: pos.offsetS,
        words: audio.words,
        timingSource: audio.timingSource,
        sentenceRanges: ranges,
        chunkDurationS: audio.durationS,
      });
      if (!here) return;
      const byHand = rt.moves !== moves;
      moves = rt.moves;
      if (loop && (byHand || here !== sentenceId)) {
        const ids = orderedSentenceIds(getChunks());
        if (ids.indexOf(here) > ids.indexOf(loop.end)) {
          // Gone past the part: by the user, or the timer came far too late.
          if (byHand) state.setLoop(null);
          else return jump(loop.start);
        }
      }
      if (byHand || here !== sentenceId) {
        sentenceId = here;
        times = 1;
        armed = spelled = false;
        lastStop = -1;
        nextStop = null;
      }
      if (turtle) {
        if (turtle.sentenceId === here) begun = true;
        else if (begun || ++strayed > STRAYED_TICKS) state.setTurtle(null); // the user went elsewhere
      }
      const range = ranges.find((r) => r.id === here);
      const exact = exactTimes(audio.timingSource);
      const how = pieces ? within(exact) : { stops: null, speed: bookSpeed() };
      if (pieces) playAt(how.speed);
      const rate = how.speed;
      if (range && how.stops && audio.words) {
        const key = `${here} ${how.stops}`;
        if (known.key !== key || known.words !== audio.words || known.read !== state.words) {
          const inside = audio.words.filter((w) => {
            const at = chunk.char_start + w.char_start;
            return at >= range.charStart && at < range.charEnd;
          });
          known = { words: audio.words, read: state.words, key, stops: stopsIn(inside, how.stops, state.language ?? "", chunk.text, wordEnds(chunk)) };
        }
        if (pos.offsetS < lastStop - 0.1) lastStop = -1; // back to the start
        // Better times can come in mid-sentence, with the stop just made a bit further on.
        const inside = how.stops;
        const stop = known.stops.find((s) => s.at > pos.offsetS - 0.02 && s.at > lastStop + 0.1 && waitAt(s, inside, rate) > 0);
        const waitS = stop ? (stop.at - pos.offsetS) / rate : Infinity;
        if (stop && nextStop !== stop.at && waitS <= (1.5 * TICK_MS) / 1000) {
          nextStop = stop.at;
          setTimeout(
            () => {
              if (nextStop !== stop.at) return;
              nextStop = null;
              if (!reached(engine, chunk.id, stop.at)) return;
              lastStop = stop.at;
              void breathe(chunk.id, stop, waitAt(stop, inside, rate));
            },
            Math.max(0, waitS * 1000),
          );
        }
      }
      const end =
        range && sentenceEndS(range, ranges, { charStart: chunk.char_start, charEnd: chunk.char_end }, audio.words, audio.durationS);
      if (!range || end == null) return;
      const last = end === audio.durationS && chunk.id === getChunks().at(-1)?.id;
      const stepInAt = last ? Math.max(end - LAST_STEP_IN_S, Math.min(audio.words.at(-1)?.e ?? 0, end - STEP_IN_S)) : end - STEP_IN_S;
      const leftS = (stepInAt - pos.offsetS) / rate;
      if (leftS > (2.5 * TICK_MS) / 1000) {
        armed = true;
        if (prefs.bilingual) {
          const next = translationAfter(here);
          if (next) void clip(next.url);
        }
        return;
      }
      if (!armed) return;
      armed = false;
      const start = offsetForSentenceInChunk(chunk, range, audio.words);
      const said = turtle;
      setTimeout(
        () => {
          if (said === turtle && reached(engine, chunk.id, stepInAt, audio.durationS) && !afterPieces(here)) void stepIn(here, (end - start) / rate);
        },
        Math.max(0, leftS * 1000),
      );
    };
    const timer = setInterval(tick, TICK_MS);
    const unsubscribe = useLearningStore.subscribe((s, was) => {
      turtleChanged(s.turtle);
      if (s.prefs !== was.prefs || s.paces !== was.paces || s.language !== was.language) changed?.();
    });
    return () => {
      unsubscribe();
      clearInterval(timer);
      rt.gap?.cancel();
      rt.gap = null;
      for (const c of clips.values()) void c.then((u) => u && URL.revokeObjectURL(u));
    };
  }, [rt]);
}
