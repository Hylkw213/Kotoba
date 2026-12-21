/** Proof of concept (#161): the switch that lets earlier parts of a book
 * keep the voice they were heard in, and the book as a timeline of voices,
 * where each stretch can be given another one. */

import { Fragment, useEffect, useState } from "react";
import * as api from "../api/client";
import type { Engine } from "../api/types";
import { computeClock } from "../player/clock";
import { usePlayerOptional } from "../player/PlayerContext";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { isEngineSelectable } from "./engineAvailability";
import { formatClock } from "./SeekBar";

const POLL_MS = 1500;
const COLOURS = 5; // .mixed-voice-0 … -4 in settings.css

/** Books being watched until their parts are made (also with the panel
 * closed): then the player drops the old audio it still holds. */
const watching = new Set<string>();

async function watch(docId: string, onChange: (m: api.MixedVoices) => void, done: () => void): Promise<void> {
  if (watching.has(docId)) return;
  watching.add(docId);
  try {
    for (;;) {
      await new Promise((r) => setTimeout(r, POLL_MS));
      const mix = await api.getMixedVoices(docId);
      onChange(mix);
      if (!mix.segments.some((s) => s.to_make > 0)) break;
    }
  } catch {
    // The server is gone: whatever was made shows up next time.
  } finally {
    watching.delete(docId);
  }
  if (useReaderStore.getState().currentDoc?.id === docId) done();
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

  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    // Again and again while parts are being made.
    function load(): void {
      api
        .getMixedVoices(docId)
        .then((m) => {
          if (!live) return;
          setMix(m);
          if (!m.segments.some((s) => s.to_make > 0)) return;
          timer = setTimeout(load, POLL_MS);
          void watch(docId, () => {}, () => player?.reloadAudio());
        })
        .catch(() => {});
    }
    load();
    return () => {
      live = false;
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [docId, voiceKey]);

  if (!mix) return null;

  async function change(action: () => Promise<api.MixedVoices | void>): Promise<void> {
    setBusy(true);
    setFailed(false);
    try {
      const next = await action();
      if (!next) return; // the book's own voice changed: loaded again above
      setMix(next);
      if (next.segments.some((s) => s.to_make > 0)) void watch(docId, setMix, () => player?.reloadAudio());
      else player?.reloadAudio();
    } catch {
      setFailed(true);
    } finally {
      setBusy(false);
    }
  }

  const { segments } = mix;
  const isBookVoice = (s: api.VoiceSegment) => `${s.engine_id}|${s.voice_id}` === voiceKey;
  const startOf = (index: number) =>
    computeClock(doc?.total_words ?? 0, doc?.speed ?? 1, index, mix.total_parts, 0, durations ?? undefined);
  const total = startOf(0).totalEstimateS;
  /** Up to the next stretch, so skipped parts leave no holes. */
  const span = (i: number): [number, number] => [
    i === 0 ? 0 : startOf(segments[i].first_index).elapsedEstimateS,
    i + 1 < segments.length ? startOf(segments[i + 1].first_index).elapsedEstimateS : total,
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

  return (
    <div className="mixed-voices">
      <label>
        <input
          type="checkbox"
          checked={mix.enabled}
          disabled={busy}
          onChange={(e) => {
            const enabled = e.target.checked;
            void change(() => api.setMixedVoices(docId, enabled));
          }}
        />
        Keep earlier parts when changing voice
      </label>
      {mix.enabled && segments.length > 0 && (
        <details className="voice-timeline">
          <summary>
            Voices in this book
            <span className="voice-timeline-count">{segments.length}</span>
          </summary>
          <div className="voice-timeline-bar" aria-hidden="true">
            {segments.map((s, i) => {
              const [from, to] = span(i);
              return <span key={s.first_chunk_id} className={colour(s)} style={{ flexGrow: Math.max(to - from, 0.001) }} />;
            })}
          </div>
          <ul>
            {segments.map((s, i) => {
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
                      title={`Read this stretch in ${voiceName(...(voiceKey.split("|", 2) as [string, string]))}, like the rest of the book`}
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
        </details>
      )}
      {(failed || mix.error) && (
        <p role="alert">
          {failed ? "That didn't work. Try again." : `Some parts couldn't be made and keep their old voice: ${mix.error}`}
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
