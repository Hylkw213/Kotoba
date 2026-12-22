/** "Prepare" a book (Library ⋯ menu): choose the voice model and voice to
 * prepare it with, seeing about how long each model would take on this
 * computer (ADR 0038). A model that isn't downloaded can be downloaded
 * from here; it becomes selectable once it is ready. Confirming switches
 * the book to the chosen model/voice if it changed, then queues it.
 *
 * Every voice can be heard before its model is downloaded: each row of the
 * voice list plays the sample shipped for it (`lib/voiceSamples.ts`).
 *
 * Estimates: `lib/prepareEstimate.ts` (the book's remaining audio length
 * divided by the model's speed here, measured once it has made some
 * audio). */
import { useEffect, useMemo, useState } from "react";
import { enginePreviewUrl } from "../api/client";
import { loadSampleIndex, modelVoices, sampleUrlFor, type SampleIndex } from "../lib/voiceSamples";
import type { Document, Engine, VoiceModel } from "../api/types";
import { languageName, sameLanguage } from "../lib/language";
import {
  formatEstimate,
  formatSize,
  prepareSeconds,
  remainingAudioSeconds,
} from "../lib/prepareEstimate";
import { useFavouriteVoices } from "../lib/useFavouriteVoices";
import { useVoicePreview } from "../lib/useVoicePreview";
import { useEscapeToClose } from "../lib/useEscapeToClose";
import { useModelsStore } from "../store/models";
import { useReaderStore } from "../store/reader";
import { IconCheck, IconClose, IconPlay, IconStar, IconStop } from "./modalIcons";
import { isAvailable } from "../lib/voiceModels";
import { sectionsOf } from "./EngineVoicePicker";

type Voice = Engine["voices"][number];

/** Whether `model` speaks `language`: it has a voice in it (running or
 * shipped), or its catalog lists the language. */
export function modelSpeaks(
  model: VoiceModel,
  engine: Engine | undefined,
  index: SampleIndex,
  language: string | null,
): boolean {
  if (!language) return true;
  if (modelVoices(engine, index, model.id, language).length > 0) return true;
  return model.languages.some((l) => sameLanguage(l, language));
}

/** The voice to start on: the book's own when it is on this model, else
 * the model's default, else its first voice in the language. */
export function defaultVoice(voices: Voice[], engine: Engine | undefined, modelId: string, doc: Document): string | null {
  if (modelId === doc.engine_id && voices.some((v) => v.id === doc.voice_id)) return doc.voice_id ?? null;
  if (engine && voices.some((v) => v.id === engine.default_voice)) return engine.default_voice;
  return voices[0]?.id ?? null;
}

/** A voice's name, with its language when another voice in the list has
 * the same name (VoxCPM2's Clara speaks American and British English). */
export function voiceName(v: Voice, all: Voice[]): string {
  const twin = all.some((o) => o !== v && o.name === v.name);
  return twin && v.language_label ? `${v.name} (${v.language_label})` : v.name;
}

/** What a model that is on is doing, until it is ready. */
export function stateText(m: VoiceModel): string {
  if (m.state === "downloading") return `Downloading ${Math.round(m.progress?.pct ?? 0)}%`;
  if (m.state === "loading") return m.downloaded ? "Getting ready…" : "Downloading…";
  return "Starting…";
}

export function PrepareDialog({
  doc: one,
  docs: many,
  fractions,
  onClose,
  onPrepared,
}: {
  /** One book (Library ⋯ > Prepare) ... */
  doc?: Document;
  /** ... or several (Storage selection): each switches to the chosen
   * model/voice if it isn't on it already, then all are queued. */
  docs?: Document[];
  /** How much of each book is prepared in its current voice, when the
   * caller knows (Storage); else the loaded synthesis progress. */
  fractions?: Record<string, number>;
  onClose: () => void;
  onPrepared?: () => void;
}) {
  const all = useMemo(() => many ?? (one ? [one] : []), [many, one]);
  // The first book stands in for the others where one is needed (the
  // model/voice to start on, the "current" tag).
  const doc = all[0];
  useEscapeToClose(onClose);
  const models = useModelsStore((s) => s.models);
  const loadModels = useModelsStore((s) => s.load);
  const modelsLoaded = useModelsStore((s) => s.loaded);
  const setEnabled = useModelsStore((s) => s.setEnabled);
  const engines = useReaderStore((s) => s.engines);
  const progress = useReaderStore((s) => s.synthesisProgress);
  const updateDoc = useReaderStore((s) => s.updateDocumentSettingsById);
  const enqueue = useReaderStore((s) => s.enqueueGeneration);

  // Always fetch afresh on open: live updates (`models.changed`) can be
  // missed while the events connection reconnects (an api restart).
  useEffect(() => {
    void loadModels();
  }, [loadModels]);

  // The books' shared language; null (every voice) when they differ.
  const language = all.every((d) => sameLanguage(d.language ?? "", doc.language ?? "")) ? (doc.language ?? null) : null;
  const fractionOf = (d: Document) => fractions?.[d.id] ?? progress[d.id]?.fraction ?? 0;
  const fullS = all.reduce((n, d) => n + (remainingAudioSeconds(d.total_words, d.speed || 1, 0) ?? 0), 0);
  const leftS = all.reduce((n, d) => n + (remainingAudioSeconds(d.total_words, d.speed || 1, fractionOf(d)) ?? 0), 0);
  /** Audio a model would still have to make: what's left for books already
   * on it, the whole book for the others (switching starts over). */
  const audioFor = (id: string): number | null => {
    const n = all.reduce(
      (sum, d) => sum + (remainingAudioSeconds(d.total_words, d.speed || 1, d.engine_id === id ? fractionOf(d) : 0) ?? 0),
      0,
    );
    return n > 0 ? n : null;
  };
  const fractionDone = fullS > 0 ? 1 - leftS / fullS : 0;
  const [modelId, setModelId] = useState<string>(doc.engine_id || "kokoro");
  const engine = engines.find((e) => e.id === modelId);
  const [index, setIndex] = useState<SampleIndex>({});
  useEffect(() => {
    let live = true;
    void loadSampleIndex().then((i) => live && setIndex(i));
    return () => {
      live = false;
    };
  }, []);
  const [voiceId, setVoiceId] = useState<string | null>(doc.voice_id ?? null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // One sample plays at a time: a model's bundled sample ("m:<id>") or the
  // chosen voice live ("v:<engine>/<voice>").
  const preview = useVoicePreview();
  const playing = preview.playing;
  const play = (key: string, url: string) => preview.toggle(key, [url]);
  const { favourites, isFavourite, toggleFavourite } = useFavouriteVoices();

  // A newly picked model (or its voices arriving once it is ready) picks a
  // sensible voice unless the current one still fits.
  const voices = useMemo(() => modelVoices(engine, index, modelId, language), [engine, index, modelId, language]);
  useEffect(() => {
    if (!voiceId || !voices.some((v) => v.id === voiceId)) setVoiceId(defaultVoice(voices, engine, modelId, doc));
  }, [voices, voiceId, engine, modelId, doc]);

  // The voices by language (American English, British English, ...), the
  // user's own last, as in the voice panel.
  const sections = useMemo(() => sectionsOf(voices, null, null), [voices]);

  const selected = models.find((m) => m.id === modelId);
  // Any model can be chosen, to hear its voices. One that is on but still
  // downloading or starting can be prepared with: the book waits in the
  // queue until it is ready. One that is off has to be downloaded first.
  const needsDownload = !!selected && !selected.enabled;
  const ready = !!selected?.enabled && selected.state !== "error" && voices.length > 0 && !!voiceId;

  /** The sample for one voice: the shipped clip, else (a mix of the user's
   * own) the running engine's live preview. */
  function voiceSample(engineId: string, id: string): string | null {
    const shipped = sampleUrlFor(index, engineId, id);
    if (shipped) return shipped;
    const m = models.find((x) => x.id === engineId);
    return m?.state === "ready" ? enginePreviewUrl(engineId, id) : null;
  }
  /** Favourites that can read these books, on any model listed here. */
  const favouriteVoices = favourites.flatMap((f) => {
    if (!models.some((m) => m.id === f.engine_id && isAvailable(m))) return [];
    const own = modelVoices(engines.find((e) => e.id === f.engine_id), index, f.engine_id, language);
    const voice = own.find((v) => v.id === f.voice_id);
    return voice ? [{ engineId: f.engine_id, voice, name: voiceName(voice, own) }] : [];
  });
  const switching = all.some((d) => modelId !== d.engine_id || voiceId !== d.voice_id);
  const sameModel = all.every((d) => d.engine_id === doc.engine_id);
  const currentName = sameModel ? (models.find((m) => m.id === doc.engine_id)?.display_name ?? doc.engine_id) : null;

  async function prepare() {
    if (!voiceId) return;
    setBusy(true);
    setError(null);
    try {
      for (const d of all) {
        if (modelId !== d.engine_id || voiceId !== d.voice_id) await updateDoc(d.id, { engine_id: modelId, voice_id: voiceId });
        await enqueue(d.id);
      }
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

  /** One voice to choose; `group` is the radio group it belongs to. */
  function voiceRow(group: string, engineId: string, v: Voice, name: string, about: string | null | undefined) {
    const url = voiceSample(engineId, v.id);
    const key = `v:${engineId}/${v.id}`;
    const checked = engineId === modelId && v.id === voiceId;
    const choose = () => {
      setModelId(engineId);
      setVoiceId(v.id);
    };
    const favourite = isFavourite(engineId, v.id);
    return (
      <li key={key} className={`prepare-voice-row${checked ? " selected" : ""}`} data-voice={v.id}>
        <button
          type="button"
          className={`prepare-voice-play${playing === key ? " playing" : ""}`}
          aria-label={`${playing === key ? "Stop" : "Play"} ${v.name}`}
          disabled={!url}
          title={url ? undefined : "No sample for this voice yet"}
          onClick={() => {
            choose();
            if (url) play(key, url);
          }}
        >
          {playing === key ? <IconStop aria-hidden="true" /> : <IconPlay aria-hidden="true" />}
        </button>
        <label className="prepare-voice-main">
          <input type="radio" name={group} value={v.id} checked={checked} onChange={choose} />
          <span className="prepare-voice-name">{name}</span>
          {about && <span className="prepare-voice-desc">{about}</span>}
        </label>
        {checked && <IconCheck className="prepare-voice-check" aria-hidden="true" />}
        <button
          type="button"
          className="voice-row-favourite"
          aria-label={`Favourite ${v.name}`}
          aria-pressed={favourite}
          title={favourite ? "Remove from favourites" : "Add to favourites"}
          onClick={() => toggleFavourite(engineId, v.id)}
        >
          <IconStar on={favourite} />
        </button>
      </li>
    );
  }

  // A model this computer can't run isn't a choice here (Settings says why).
  const options = models.filter(isAvailable);
  return (
    <div className="modal-overlay" onClick={onClose}>
      <div
        className="modal prepare-dialog"
        role="dialog"
        aria-label={all.length === 1 ? `Prepare ${doc.title}` : `Prepare ${all.length} books`}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header">
          <h2>Prepare</h2>
          <button className="modal-close" aria-label="Close" onClick={onClose}>
            <IconClose />
          </button>
        </div>
        <div className="prepare-body">
        <div className="prepare-book">
        <p className="prepare-book-title" title={all.length > 1 ? all.map((d) => d.title).join("\n") : undefined}>
          {all.length === 1 ? doc.title : `${all.length} books`}
        </p>
        <p className="prepare-summary">
          {[
            language ? languageName(language) : null,
            fullS > 0
              ? `${formatEstimate(fullS)} of audio${fractionDone > 0 ? `, ${Math.round(fractionDone * 100)}% already prepared` : ""}`
              : null,
          ]
            .filter(Boolean)
            .join(" · ")}
        </p>
        </div>

        <div className="prepare-section">
        <div className="prepare-section-head">
          <span>Voice model</span>
          <span className="prepare-section-meta">Times for this computer</span>
        </div>
        <div className="prepare-models" role="radiogroup" aria-label="Voice model">
          {!modelsLoaded && <p className="settings-loading">Loading…</p>}
          {options.map((m) => {
            const eng = engines.find((e) => e.id === m.id);
            const speaks = modelSpeaks(m, eng, index, language);
            const mVoices = modelVoices(eng, index, m.id, language);
            const listenVoice = defaultVoice(mVoices, eng, m.id, doc);
            const listenUrl = listenVoice ? voiceSample(m.id, listenVoice) : null;
            const est = formatEstimate(prepareSeconds(audioFor(m.id), m));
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
                      {sameModel && m.id === doc.engine_id && <span className="prepare-model-tag">current</span>}
                    </span>
                    <span className="prepare-model-desc">
                      {!speaks
                        ? `Doesn't speak ${language ? languageName(language) : "this language"}`
                        : est
                          ? `Ready in ${est}`
                          : audioFor(m.id) == null && all.every((d) => d.engine_id === m.id) && fullS > 0
                            ? "Already prepared"
                            : null}
                    </span>
                  </span>
                </label>
                {speaks && listenUrl && (
                  <button
                    type="button"
                    className="prepare-listen"
                    aria-label={`${playing === `m:${m.id}` ? "Stop" : "Listen to"} ${m.display_name}`}
                    onClick={() => play(`m:${m.id}`, listenUrl)}
                  >
                    {playing === `m:${m.id}` ? <IconStop aria-hidden="true" /> : <IconPlay aria-hidden="true" />}
                    {playing === `m:${m.id}` ? "Stop" : "Listen"}
                  </button>
                )}
                {speaks && !usable && (
                  <span className="prepare-model-state">
                    {m.state === "off" ? (
                      m.downloaded ? "Off" : `Not downloaded${formatSize(m.download_mb) ? ` · ${formatSize(m.download_mb)}` : ""}`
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
        </div>

        {favouriteVoices.length > 0 && (
          <div className="prepare-section prepare-favourites">
            <div className="prepare-section-head">
              <span>Favourites</span>
            </div>
            <ul className="prepare-voice-list" role="radiogroup" aria-label="Favourites">
              {favouriteVoices.map((f) =>
                voiceRow("prepare-favourite", f.engineId, f.voice, f.name, models.find((m) => m.id === f.engineId)?.display_name),
              )}
            </ul>
          </div>
        )}

        {selected && voices.length > 0 && (
          <div className="prepare-section prepare-voices">
            <div className="prepare-section-head">
              <span>Voice</span>
              <span className="prepare-section-meta">
                {voices.length} {voices.length === 1 ? "voice" : "voices"}
                {language ? ` in ${languageName(language)}` : ""}
              </span>
            </div>
            <div className="prepare-voice-list" role="radiogroup" aria-label="Voice">
              {sections.map(([label, list]) => (
                <div key={label} className="prepare-voice-group" role="group" aria-label={sections.length > 1 ? label : undefined}>
                  {sections.length > 1 && <div className="prepare-voice-group-name">{label}</div>}
                  <ul>{list.map((v) => voiceRow("prepare-voice", modelId, v, voiceName(v, voices), v.description))}</ul>
                </div>
              ))}
            </div>
          </div>
        )}

        {switching && fractionDone > 0 && ready && (
          <p className="prepare-note">
            {currentName
              ? `The ${Math.round(fractionDone * 100)}% already prepared with ${currentName} will be prepared again with the new voice.`
              : "Audio already prepared in another voice will be prepared again with the new voice."}
          </p>
        )}
        {error && <p className="voice-model-error">{error}</p>}

        <div className="modal-actions">
          <button type="button" className="settings-voice-button" onClick={onClose}>
            Cancel
          </button>
          {needsDownload ? (
            <button type="button" className="settings-save" onClick={() => void download(modelId)}>
              {selected?.downloaded
                ? `Turn on ${selected.display_name}`
                : `Download ${selected?.display_name}${formatSize(selected?.download_mb) ? ` · ${formatSize(selected?.download_mb)}` : ""}`}
            </button>
          ) : (
            <button type="button" className="settings-save" disabled={!ready || busy} onClick={() => void prepare()}>
              {busy ? "Preparing…" : "Prepare"}
            </button>
          )}
        </div>
        </div>
      </div>
    </div>
  );
}
