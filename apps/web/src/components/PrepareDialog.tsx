/** "Prepare" a book (Library ⋯ menu): choose the voice model and voice to
 * prepare it with, seeing about how long each model would take on this
 * computer (ADR 0038). A model that isn't downloaded can be downloaded
 * from here; it becomes selectable once it is ready. Confirming switches
 * the book to the chosen model/voice if it changed, then queues it.
 *
 * Estimates: `lib/prepareEstimate.ts` (the book's remaining audio length
 * divided by the model's speed here, measured once it has made some
 * audio). */
import { useEffect, useMemo, useRef, useState } from "react";
import { enginePreviewUrl } from "../api/client";
import type { Document, Engine, VoiceModel } from "../api/types";
import { languageName, primaryLanguage, sameLanguage, voiceLanguage } from "../lib/language";
import {
  formatEstimate,
  formatSize,
  prepareSeconds,
  remainingAudioSeconds,
} from "../lib/prepareEstimate";
import { useEscapeToClose } from "../lib/useEscapeToClose";
import { useModelsStore } from "../store/models";
import { useReaderStore } from "../store/reader";
import { IconClose } from "./modalIcons";

type Voice = Engine["voices"][number];

/** The voices of `engine` that can read a book in `language` (every voice
 * when the language is unknown). */
export function voicesFor(engine: Engine | undefined, language: string | null): Voice[] {
  if (!engine) return [];
  const all = engine.voices.filter((v) => v.installed !== false || !v.blend);
  return language ? all.filter((v) => sameLanguage(voiceLanguage(v), language)) : all;
}

/** Whether `model` speaks `language` (from the running engine's voices, or
 * the catalog's language list while it is off). */
export function modelSpeaks(model: VoiceModel, engine: Engine | undefined, language: string | null): boolean {
  if (!language) return true;
  if (engine && engine.voices.length > 0) return voicesFor(engine, language).length > 0;
  return model.languages.some((l) => sameLanguage(l, language));
}

function defaultVoice(engine: Engine | undefined, doc: Document, language: string | null): string | null {
  const voices = voicesFor(engine, language);
  if (engine?.id === doc.engine_id && voices.some((v) => v.id === doc.voice_id)) return doc.voice_id;
  if (voices.some((v) => v.id === engine?.default_voice)) return engine!.default_voice;
  return voices[0]?.id ?? null;
}

/** Short narration samples recorded with each model and shipped with the
 * app (`public/voice-samples/`), so a model can be heard before it is
 * downloaded. Same two sentences in each language. */
export const BUNDLED_SAMPLES: Record<string, string[]> = {
  kokoro: ["en", "es"],
  kitten: ["en", "nl", "es"],
  zonos: ["en", "nl", "es"],
  voxcpm: ["en", "nl", "es"],
};

/** The bundled sample of `modelId` in the book's language, else English. */
export function sampleUrl(modelId: string, language: string | null): string | null {
  const langs = BUNDLED_SAMPLES[modelId];
  if (!langs) return null;
  const want = primaryLanguage(language);
  const lang = want && langs.includes(want) ? want : langs.includes("en") ? "en" : langs[0];
  return `${import.meta.env.BASE_URL}voice-samples/${modelId}-${lang}.opus`;
}

/** The option text for a voice: its name, its language when another voice
 * in the list has the same name (VoxCPM2's Clara speaks American and
 * British English), and its description. */
export function voiceOptionLabel(v: Voice, all: Voice[]): string {
  const twin = all.some((o) => o !== v && o.name === v.name);
  const lang = twin && v.language_label ? ` (${v.language_label})` : "";
  return `${v.name}${lang}${v.description ? ` — ${v.description}` : ""}`;
}

/** What a model that is on is doing, until it is ready. */
export function stateText(m: VoiceModel): string {
  if (m.state === "downloading") return `Downloading ${Math.round(m.progress?.pct ?? 0)}%`;
  if (m.state === "loading") return m.downloaded ? "Getting ready…" : "Downloading…";
  return "Starting…";
}

export function PrepareDialog({
  doc,
  onClose,
  onPrepared,
}: {
  doc: Document;
  onClose: () => void;
  onPrepared?: () => void;
}) {
  useEscapeToClose(onClose);
  const models = useModelsStore((s) => s.models);
  const loadModels = useModelsStore((s) => s.load);
  const modelsLoaded = useModelsStore((s) => s.loaded);
  const setEnabled = useModelsStore((s) => s.setEnabled);
  const engines = useReaderStore((s) => s.engines);
  const fractionDone = useReaderStore((s) => s.synthesisProgress[doc.id]?.fraction ?? 0);
  const updateDoc = useReaderStore((s) => s.updateDocumentSettingsById);
  const enqueue = useReaderStore((s) => s.enqueueGeneration);

  // Always fetch afresh on open: live updates (`models.changed`) can be
  // missed while the events connection reconnects (an api restart).
  useEffect(() => {
    void loadModels();
  }, [loadModels]);

  const language = doc.language ?? null;
  const audioS = remainingAudioSeconds(doc.total_words, doc.speed || 1, fractionDone);
  const [modelId, setModelId] = useState<string>(doc.engine_id || "kokoro");
  const engine = engines.find((e) => e.id === modelId);
  const [voiceId, setVoiceId] = useState<string | null>(() => defaultVoice(engines.find((e) => e.id === modelId), doc, language));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // One sample plays at a time: a model's bundled sample ("m:<id>") or the
  // chosen voice live ("v:<engine>/<voice>").
  const [playing, setPlaying] = useState<string | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  useEffect(
    () => () => {
      audioRef.current?.pause();
      audioRef.current = null;
    },
    [],
  );
  function play(key: string, url: string) {
    if (!audioRef.current) {
      audioRef.current = new Audio();
      audioRef.current.addEventListener("ended", () => setPlaying(null));
      audioRef.current.addEventListener("error", () => setPlaying(null));
    }
    const audio = audioRef.current;
    if (playing === key) {
      audio.pause();
      setPlaying(null);
      return;
    }
    audio.src = url;
    setPlaying(key);
    void audio.play().catch(() => setPlaying(null));
  }

  // A newly picked model (or its voices arriving once it is ready) picks a
  // sensible voice unless the current one still fits.
  const voices = useMemo(() => voicesFor(engine, language), [engine, language]);
  useEffect(() => {
    if (!voiceId || !voices.some((v) => v.id === voiceId)) setVoiceId(defaultVoice(engine, doc, language));
  }, [voices, voiceId, engine, doc, language]);

  const selected = models.find((m) => m.id === modelId);
  // A model that is on but still downloading or starting can be chosen:
  // the book waits in the queue until it is ready.
  const ready = !!selected?.enabled && selected.state !== "error" && voices.length > 0 && !!voiceId;
  const switching = modelId !== doc.engine_id || voiceId !== doc.voice_id;
  const currentName = models.find((m) => m.id === doc.engine_id)?.display_name ?? doc.engine_id;

  async function prepare() {
    if (!voiceId) return;
    setBusy(true);
    setError(null);
    try {
      if (switching) await updateDoc(doc.id, { engine_id: modelId, voice_id: voiceId });
      await enqueue(doc.id);
      onPrepared?.();
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  async function retry(id: string) {
    setError(null);
    try {
      await setEnabled(id, false);
      await setEnabled(id, true);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  async function download(id: string) {
    setError(null);
    try {
      await setEnabled(id, true);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  const options = models.length > 0 ? models : [];
  return (
    <div className="modal-overlay" onClick={onClose}>
      <div
        className="modal prepare-dialog"
        role="dialog"
        aria-label={`Prepare ${doc.title}`}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header">
          <h2>Prepare “{doc.title}”</h2>
          <button className="modal-close" aria-label="Close" onClick={onClose}>
            <IconClose />
          </button>
        </div>
        <p className="prepare-summary">
          {[
            language ? languageName(language) : null,
            audioS != null
              ? `${formatEstimate(audioS)?.replace(/^about /, "about ")} of audio${fractionDone > 0 ? `, ${Math.round(fractionDone * 100)}% already prepared` : ""}`
              : null,
          ]
            .filter(Boolean)
            .join(" · ")}
        </p>
        <p className="prepare-hint">Choose the voice model to prepare it with. Times are for this computer.</p>

        <div className="prepare-models" role="radiogroup" aria-label="Voice model">
          {!modelsLoaded && <p className="settings-loading">Loading…</p>}
          {options.map((m) => {
            const eng = engines.find((e) => e.id === m.id);
            const speaks = modelSpeaks(m, eng, language);
            const est = formatEstimate(prepareSeconds(audioS, m));
            const usable = speaks && m.state === "ready";
            const checked = m.id === modelId;
            return (
              <div
                key={m.id}
                className={`prepare-model${checked ? " selected" : ""}${speaks ? "" : " unavailable"}`}
                data-model={m.id}
              >
                <label className="prepare-model-main">
                  <input
                    type="radio"
                    name="prepare-model"
                    value={m.id}
                    checked={checked}
                    disabled={!speaks}
                    onChange={() => setModelId(m.id)}
                  />
                  <span className="prepare-model-text">
                    <span className="prepare-model-name">
                      {m.display_name}
                      {m.id === doc.engine_id && <span className="prepare-model-tag">current</span>}
                    </span>
                    <span className="prepare-model-desc">
                      {!speaks
                        ? `Doesn't speak ${language ? languageName(language) : "this language"}`
                        : est
                          ? `Ready in ${est}`
                          : null}
                    </span>
                  </span>
                </label>
                {speaks && sampleUrl(m.id, language) && (
                  <button
                    type="button"
                    className="dl-link prepare-listen"
                    aria-label={`${playing === `m:${m.id}` ? "Stop" : "Listen to"} ${m.display_name}`}
                    onClick={() => play(`m:${m.id}`, sampleUrl(m.id, language)!)}
                  >
                    {playing === `m:${m.id}` ? "■ Stop" : "▶ Listen"}
                  </button>
                )}
                {speaks && !usable && (
                  <span className="prepare-model-state">
                    {m.state === "off" ? (
                      <button type="button" className="settings-voice-button" onClick={() => void download(m.id)}>
                        {m.downloaded ? "Turn on" : `Download${formatSize(m.download_mb) ? ` · ${formatSize(m.download_mb)}` : ""}`}
                      </button>
                    ) : m.state === "error" ? (
                      <span className="voice-model-error" title={m.error ?? undefined}>
                        Couldn't start{" "}
                        <button type="button" className="dl-link" onClick={() => void retry(m.id)}>
                          Try again
                        </button>
                      </span>
                    ) : (
                      <span role="status">{stateText(m)}</span>
                    )}
                  </span>
                )}
              </div>
            );
          })}
        </div>

        {selected && ready && (
          <div className="prepare-voice">
            <span aria-hidden="true">Voice</span>
            <select value={voiceId ?? ""} onChange={(e) => setVoiceId(e.target.value)} aria-label="Voice">
              {voices.map((v) => (
                <option key={v.id} value={v.id}>
                  {voiceOptionLabel(v, voices)}
                </option>
              ))}
            </select>
            {selected.state === "ready" && voiceId && (
              <button
                type="button"
                className="settings-voice-button prepare-voice-play"
                aria-label={playing === `v:${modelId}/${voiceId}` ? "Stop" : "Play this voice"}
                title="Play this voice"
                onClick={() => play(`v:${modelId}/${voiceId}`, enginePreviewUrl(modelId, voiceId))}
              >
                {playing === `v:${modelId}/${voiceId}` ? "■" : "▶"}
              </button>
            )}
          </div>
        )}

        {switching && fractionDone > 0 && ready && (
          <p className="prepare-note">
            The {Math.round(fractionDone * 100)}% already prepared with {currentName} will be prepared again with the
            new voice.
          </p>
        )}
        {error && <p className="voice-model-error">{error}</p>}

        <div className="modal-actions">
          <button type="button" className="settings-voice-button" onClick={onClose}>
            Cancel
          </button>
          <button type="button" className="settings-save" disabled={!ready || busy} onClick={() => void prepare()}>
            {busy ? "Preparing…" : "Prepare"}
          </button>
        </div>
      </div>
    </div>
  );
}
