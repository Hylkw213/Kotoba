/** A book in more than one voice (#161, ADR 46): says so in the Voice panel,
 * with the book as a timeline of voices, where each stretch can be given
 * another one, and a way back to one voice. Nothing for a book in one voice. */

import { Fragment, useEffect, useState } from "react";
import * as api from "../api/client";
import type { Engine } from "../api/types";
import { unknownChunkEstimateS } from "../player/clock";
import { usePlayerOptional } from "../player/PlayerContext";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { isEngineSelectable } from "./engineAvailability";
import { formatChapterLength } from "./chapterLengths";
import { formatClock } from "../lib/format";

const POLL_MS = 1500;
const COLOURS = 5; // .mixed-voice-0 … -4 in settings.css
const ROWS = 50; // shown at once: a book can have hundreds of stretches
const THIN_BAR = 40; // more stretches than this: no gaps between them in the bar
/** The part being heard and what the player may have fetched after it. */
const NEAR_PARTS = 6;

/** Books being watched until their parts are made (also with the panel
 * closed): then the player drops the old audio it still holds. */
const watching = new Map<string, Set<number>>(); // book -> the parts waited for

const shown = new Set<(docId: string, m: api.MixedVoices) => void>();

/** `reload` drops what the player holds, which interrupts it for a moment: so
 * only when parts it may hold were made and none of those is waiting any
 * more, and once at the end. */
async function watch(docId: string, first: api.MixedVoices, reload: () => void): Promise<void> {
  const already = watching.get(docId);
  if (already) {
    first.waiting.forEach((i) => already.add(i)); // they can be made before the next look
    return;
  }
  const waiting = new Set(first.waiting);
  watching.set(docId, waiting);
  const isOpen = () => useReaderStore.getState().currentDoc?.id === docId;
  let made = false; // since the last reload
  let madeNear = false;
  try {
    while (waiting.size > 0) {
      await new Promise((r) => setTimeout(r, POLL_MS));
      const mix = await api.getMixedVoices(docId);
      shown.forEach((show) => show(docId, mix));
      const now = new Set(mix.waiting);
      const at = playingIndex();
      const near = (i: number) => at >= 0 && i >= at && i < at + NEAR_PARTS;
      for (const i of waiting) {
        if (now.has(i)) continue;
        made = true;
        madeNear ||= near(i);
      }
      waiting.clear();
      now.forEach((i) => waiting.add(i));
      if (madeNear && ![...now].some(near) && isOpen()) {
        made = madeNear = false;
        reload();
      }
    }
  } catch {
    // The server is gone: whatever was made shows up next time.
  } finally {
    watching.delete(docId);
  }
  if (made && isOpen()) reload();
}

function playingIndex(): number {
  const id = useAudioStore.getState().currentChunkId;
  return id === null ? -1 : useReaderStore.getState().chunks.findIndex((c) => c.id === id);
}

/** Where each part starts, in seconds of listening, and last the total: what
 * the player bar's clock says (`computeClock`), worked out once for all. */
export function partStarts(totalWords: number, speed: number, parts: number, durations?: (number | null)[]): number[] {
  const unknown = unknownChunkEstimateS(totalWords, parts, durations);
  const starts = [0];
  for (let i = 0; i < parts; i++) starts.push(starts[i] + (durations?.[i] ?? unknown) / (speed > 0 ? speed : 1));
  return starts;
}

export function MixedVoices({
  docId,
  voiceKey,
  voiceName,
  engines,
}: {
  docId: string;
  /** Changes with the book's voice, which changes the mix. */
  voiceKey: string;
  voiceName: (engineId: string, voiceId: string) => string;
  engines: Engine[];
}) {
  const player = usePlayerOptional();
  const doc = useReaderStore((s) => s.currentDoc);
  const durations = useAudioStore((s) => s.chunkDurationsS);
  const [mix, setMix] = useState<api.MixedVoices | null>(null);
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState(false);
  const [rows, setRows] = useState(ROWS);
  const [asking, setAsking] = useState(false);

  useEffect(() => {
    let live = true;
    const show = (id: string, m: api.MixedVoices) => {
      if (id === docId) setMix(m);
    };
    shown.add(show);
    api
      .getMixedVoices(docId)
      .then((m) => {
        if (!live) return;
        setMix(m);
        void watch(docId, m, () => player?.reloadAudio());
      })
      .catch(() => {});
    return () => {
      live = false;
      shown.delete(show);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [docId, voiceKey]);

  if (!mix || (mix.segments.length < 2 && !mix.mix_id && !mix.error && !failed)) return null;

  async function change(action: () => Promise<api.MixedVoices | void>): Promise<void> {
    setBusy(true);
    setFailed(false);
    try {
      const next = await action();
      if (!next) return; // the book's own voice changed: loaded again above
      setMix(next);
      if (next.waiting.length > 0) void watch(docId, next, () => player?.reloadAudio());
      else player?.reloadAudio();
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  const { segments } = mix;
  const isBookVoice = (s: api.VoiceSegment) => `${s.engine_id}|${s.voice_id}` === voiceKey;
  const starts = partStarts(doc?.total_words ?? 0, doc?.speed ?? 1, mix.total_parts, durations ?? undefined);
  /** Up to the next stretch, so skipped parts leave no holes. */
  const span = (i: number): [number, number] => [
    i === 0 ? 0 : starts[segments[i].first_index],
    i + 1 < segments.length ? starts[segments[i + 1].first_index] : starts[mix.total_parts],
  ];
  const keys = [...new Set(segments.map((s) => `${s.engine_id}|${s.voice_id}`))];
  const colour = (s: api.VoiceSegment) => `mixed-voice-${keys.indexOf(`${s.engine_id}|${s.voice_id}`) % COLOURS}`;

  function pick(s: api.VoiceSegment, isLast: boolean, value: string): void {
    const at = value.indexOf("|");
    const [engineId, voiceId] = [value.slice(0, at), value.slice(at + 1)];
    void change(async () => {
      // The stretch the book goes on in: the book itself changes voice.
      if (isLast && isBookVoice(s) && player) await player.setEngineVoice(engineId, voiceId, s.first_chunk_id);
      else return api.setVoiceRange(docId, s, { engine_id: engineId, voice_id: voiceId });
    });
  }

  const bookVoice = voiceName(...(voiceKey.split("|", 2) as [string, string]));
  const oneVoice = () => {
    setAsking(false);
    void change(() => api.setOneVoice(docId));
  };

  return (
    <div className="mixed-voices">
      {segments.length > 1 && (
        <details className="voice-timeline">
          <summary>
            Voices in this book
            <span className="voice-timeline-count">{segments.length}</span>
          </summary>
          <div className={`voice-timeline-bar${segments.length > THIN_BAR ? " is-thin" : ""}`} aria-hidden="true">
            {segments.map((s, i) => {
              const [from, to] = span(i);
              return <span key={s.first_chunk_id} className={colour(s)} style={{ flexGrow: Math.max(to - from, 0.001) }} />;
            })}
          </div>
          <ul>
            {segments.slice(0, rows).map((s, i) => {
              const [from, to] = span(i);
              // Its audio stays; only the voice itself is gone.
              const found = voiceName(s.engine_id, s.voice_id);
              const name = found === s.voice_id ? "Deleted voice" : found;
              const when = `${formatClock(from)} – ${formatClock(to)}`;
              const value = `${s.engine_id}|${s.voice_id}`;
              return (
                <li key={s.first_chunk_id}>
                  <span className={`voice-timeline-dot ${colour(s)}`} aria-hidden="true" />
                  <span className="voice-timeline-text">
                    <select
                      aria-label={`Voice from ${when}`}
                      value={value}
                      disabled={busy}
                      onChange={(e) => pick(s, i === segments.length - 1, e.target.value)}
                    >
                      <VoiceOptions engines={engines.filter((e) => e.id === voiceKey.split("|", 1)[0])} value={value} name={name} />
                    </select>
                    <span className="voice-timeline-when">
                      {when}
                      {s.to_make > 0 && ` · making ${s.parts - s.to_make} of ${s.parts}`}
                    </span>
                  </span>
                  {!isBookVoice(s) && (
                    <button
                      type="button"
                      className="voice-picker-manage"
                      aria-label={`Remove ${name} from ${when}`}
                      title={`Read this stretch in ${bookVoice}, like the rest of the book`}
                      disabled={busy}
                      onClick={() => void change(() => api.setVoiceRange(docId, s, null))}
                    >
                      Remove
                    </button>
                  )}
                </li>
              );
            })}
          </ul>
          {segments.length > rows && (
            <button type="button" className="voice-picker-manage" onClick={() => setRows(rows + ROWS)}>
              Show more ({segments.length - rows} left)
            </button>
          )}
        </details>
      )}
      {segments.length > 1 &&
        (asking ? (
          <div className="mixed-voices-ask" role="group" aria-label={`Use ${bookVoice} for the whole book`}>
            <p>
              {mix.remake_parts === 1 ? "1 part has" : `${mix.remake_parts} parts have`} to be made again in {bookVoice} (
              {formatChapterLength(mix.remake_seconds)} of audio), once you go back to{" "}
              {mix.remake_parts === 1 ? "it" : "them"}.
            </p>
            <button type="button" className="settings-save" disabled={busy} onClick={oneVoice}>
              Use {bookVoice}
            </button>
            <button type="button" className="voice-picker-manage" onClick={() => setAsking(false)}>
              Cancel
            </button>
          </div>
        ) : (
          <button
            type="button"
            className="voice-picker-manage"
            disabled={busy}
            onClick={() => (mix.remake_parts > 0 ? setAsking(true) : oneVoice())}
          >
            Use {bookVoice} for the whole book
          </button>
        ))}
      {(failed || mix.error) && (
        <p role="alert">
          {failed ? "That didn't work. Try again." : `Some parts couldn't be made and keep their old voice. ${mix.error}`}
        </p>
      )}
    </div>
  );
}

function VoiceOptions({ engines, value, name }: { engines: Engine[]; value: string; name: string }) {
  const groups = engines
    .filter(isEngineSelectable)
    .map((e) => ({ id: e.id, voices: e.voices.filter((v) => v.installed !== false) }));
  const listed = groups.some((g) => g.voices.some((v) => `${g.id}|${v.id}` === value));
  return (
    <>
      {!listed && <option value={value}>{name}</option>}
      {groups.map((g) => (
        <Fragment key={g.id}>
          {g.voices.map((v) => (
            <option key={v.id} value={`${g.id}|${v.id}`}>{v.name}</option>
          ))}
        </Fragment>
      ))}
    </>
  );
}
