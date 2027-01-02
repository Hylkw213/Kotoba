/** "Prepare" a book (Library ⋯ menu): choose the voice model and voice to
 * prepare it with, seeing about how long each model would take on this
 * computer (ADR 0038). A model that isn't downloaded can be downloaded
 * from here; it becomes selectable once it is ready. Confirming switches
 * the book to the chosen model/voice if it changed, then queues it.
 *
 * A book you are in the middle of can be prepared from there on, which is
 * what is chosen first: the part already read needs no audio.
 *
 * Every voice can be heard before its model is downloaded: each row of the
 * voice list plays the sample shipped for it (`lib/voiceSamples.ts`).
 *
 * Estimates: `lib/prepareEstimate.ts` (the book's remaining audio length
 * divided by the model's speed here, measured once it has made some
 * audio). */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { enginePreviewUrl } from "../api/client";
import { loadSampleIndex, modelVoices, sampleUrlFor, type SampleIndex } from "../lib/voiceSamples";
import type { Document, Engine, VoiceModel } from "../api/types";
import { canPrepareRest } from "../lib/collections";
import { languageName, sameLanguage } from "../lib/language";
import {
  formatEstimate,
  formatSize,
  prepareSeconds,
  remainingAudioSeconds,
} from "../lib/prepareEstimate";
import { useFavouriteVoices } from "../lib/useFavouriteVoices";
import { useVoicePreview } from "../lib/useVoicePreview";
import { useModelsStore } from "../store/models";
import { useReaderStore } from "../store/reader";
import { IconClose, IconDownload, IconPlay, IconStop, IconTrash } from "../ui/icons";
import { isAvailable } from "../lib/voiceModels";
import { sectionLabelOf, sectionsOf, VoiceBrowser, VoiceRow } from "./EngineVoicePicker";
import {
  Button,
  ErrorText,
  Hint,
  IconButton,
  InlineConfirm,
  Modal,
  ModalFooter,
  ProgressRing,
  Radio,
  SegmentedControl,
} from "../ui";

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

/** Whose voice to start on: a book's, or a setting's. */
type Own = { engine_id?: string | null; voice_id?: string | null };

/** The voice to start on: `own` when it is on this model, else the
 * model's default, else its first voice in the language. */
export function defaultVoice(voices: Voice[], engine: Engine | undefined, modelId: string, own: Own): string | null {
  if (modelId === own.engine_id && voices.some((v) => v.id === own.voice_id)) return own.voice_id ?? null;
  if (engine && voices.some((v) => v.id === engine.default_voice)) return engine.default_voice;
  return voices[0]?.id ?? null;
}

/** Why this computer can't run a model, said once. */
export function unavailableLine(m: VoiceModel): string {
  if (m.unavailable === "needs_gpu") return "Needs a graphics card this computer doesn't have";
  if (m.unavailable === "card_later") return "Needs your graphics card, which isn't ready to use yet";
  return "Not available on this computer yet";
}

export function stateText(m: VoiceModel): string {
  const pct = Math.round(m.progress?.pct ?? 0);
  if (m.state === "downloading" && m.progress?.stage === "installing") return `Installing what it needs… ${pct}%`;
  if (m.state === "downloading") return `Downloading ${pct}%`;
  if (m.state === "loading") return m.downloaded ? "Getting ready…" : "Downloading…";
  return "Starting…";
}

/** What a model that isn't downloaded needs before it can be used: said
 * in its row's own line, not as a bare "Off". A downloaded one needs
 * nothing: its engine starts when it is used (ADR 0038). */
export function offNote(m: VoiceModel): string | null {
  if (m.state !== "off" || m.downloaded) return null;
  const size = formatSize(m.download_mb);
  return size ? `Downloads ${size} first` : "Downloads first";
}

/** Choosing a voice model and one of its voices: the model list (with a
 * Listen button each), favourites, then the voice panel's list (language
 * chips, search, rows with ▶, ✓ and ☆; #338). The one voice menu for
 * choosing a voice in a language: the Prepare dialog and Settings' voice
 * per language both use it. */
export function VoiceChooser({
  language,
  modelId,
  voiceId,
  onChoose,
  own,
  modelNote,
  modelTag,
  modelsMeta,
  onError,
}: {
  /** The language to choose a voice in; null: every voice. */
  language: string | null;
  modelId: string;
  voiceId: string | null;
  onChoose: (modelId: string, voiceId: string | null) => void;
  /** The voice to start on when it is on the chosen model. */
  own: Own;
  /** A usable model's line (the Prepare dialog: how long it would take). */
  modelNote?: (m: VoiceModel) => string | null;
  /** A small tag after a model's name ("current"). */
  modelTag?: (m: VoiceModel) => string | null;
  /** Right of the "Voice model" heading. */
  modelsMeta?: string;
  onError?: (message: string) => void;
}) {
  const models = useModelsStore((s) => s.models);
  const loadModels = useModelsStore((s) => s.load);
  const modelsLoaded = useModelsStore((s) => s.loaded);
  const downloadModel = useModelsStore((s) => s.download);
  const engines = useReaderStore((s) => s.engines);

  // Always fetch afresh on open: live updates (`models.changed`) can be
  // missed while the events connection reconnects (an api restart).
  useEffect(() => {
    void loadModels();
  }, [loadModels]);

  const engine = engines.find((e) => e.id === modelId);
  const [index, setIndex] = useState<SampleIndex>({});
  useEffect(() => {
    let live = true;
    void loadSampleIndex().then((i) => live && setIndex(i));
    return () => {
      live = false;
    };
  }, []);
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
    if (voiceId && voices.some((v) => v.id === voiceId)) return;
    const pick = defaultVoice(voices, engine, modelId, own);
    if (pick !== voiceId) onChoose(modelId, pick);
  }, [voices, voiceId, engine, modelId, own, onChoose]);

  // The voices by language (American English, British English, ...), the
  // user's own last: the voice panel's list, chips at the top (#338).
  const chosen = voices.find((v) => v.id === voiceId);
  const chosenLabel = chosen ? sectionLabelOf(chosen) : null;
  const sections = useMemo(() => sectionsOf(voices, null, null), [voices]);
  const selected = models.find((m) => m.id === modelId);

  /** The sample for one voice: the shipped clip, else (a mix of the user's
   * own) the running engine's live preview. */
  function voiceSample(engineId: string, id: string): string | null {
    const shipped = sampleUrlFor(index, engineId, id);
    if (shipped) return shipped;
    const m = models.find((x) => x.id === engineId);
    return m?.state === "ready" ? enginePreviewUrl(engineId, id) : null;
  }
  /** Favourites that speak the language, on any model listed here. */
  const favouriteVoices = favourites.flatMap((f) => {
    if (!models.some((m) => m.id === f.engine_id && isAvailable(m))) return [];
    const ownVoices = modelVoices(engines.find((e) => e.id === f.engine_id), index, f.engine_id, language);
    const voice = ownVoices.find((v) => v.id === f.voice_id);
    return voice ? [{ engineId: f.engine_id, voice }] : [];
  });

  const cancelDownload = useModelsStore((s) => s.cancelDownload);
  const removeDownload = useModelsStore((s) => s.removeDownload);
  // The model whose download is about to be deleted (asks first).
  const [confirmRemove, setConfirmRemove] = useState<string | null>(null);
  async function act(action: () => Promise<void>) {
    try {
      await action();
    } catch (err) {
      onError?.(err instanceof Error ? err.message : String(err));
    }
  }
  const retry = (id: string) => act(() => downloadModel(id));

  /** A model's own action, right of Listen: download it (with its size),
   * cancel a first download, or delete a download (asks first; the api
   * refuses while it is in use). Kokoro comes with the app: none. */
  function modelAction(m: VoiceModel) {
    if (!m.optional || !isAvailable(m)) return null;
    if (confirmRemove === m.id)
      return (
        <InlineConfirm
          label={`Delete the download of ${m.display_name}`}
          confirmLabel="Delete"
          cancelLabel="Keep"
          onConfirm={() => void act(() => removeDownload(m.id)).then(() => setConfirmRemove(null))}
          onCancel={() => setConfirmRemove(null)}
        >
          Delete the download?
        </InlineConfirm>
      );
    if (m.enabled && !m.downloaded)
      return (
        <IconButton size="sm" label={`Cancel downloading ${m.display_name}`} title="Cancel download" onClick={() => void act(() => cancelDownload(m.id))}>
          <IconClose aria-hidden="true" />
        </IconButton>
      );
    if (!m.downloaded) {
      const size = formatSize(m.download_mb);
      return (
        <IconButton
          size="sm"
          label={`Download ${m.display_name}${size ? ` (${size})` : ""}`}
          title={size ? `Download · ${size}` : "Download"}
          onClick={() => void act(() => downloadModel(m.id))}
        >
          <IconDownload />
        </IconButton>
      );
    }
    return (
      <IconButton size="sm" label={`Delete ${m.display_name}'s download`} title="Delete download" onClick={() => setConfirmRemove(m.id)}>
        <IconTrash aria-hidden="true" />
      </IconButton>
    );
  }

  /** One voice to choose: the voice panel's row. Its ▶ also chooses it. */
  function voiceRow(engineId: string, v: Voice, about?: string) {
    const url = voiceSample(engineId, v.id);
    const key = `v:${engineId}/${v.id}`;
    const choose = () => onChoose(engineId, v.id);
    return (
      <VoiceRow
        key={key}
        voice={v}
        about={about}
        selected={engineId === modelId && v.id === voiceId}
        state="ready"
        hasPreview={!!url}
        previewing={playing === key}
        onTogglePreview={() => {
          choose();
          if (url) play(key, url);
        }}
        favourite={isFavourite(engineId, v.id)}
        onToggleFavourite={() => toggleFavourite(engineId, v.id)}
        onChoose={choose}
      />
    );
  }

  // A model this computer can't run is listed dimmed, with the reason, so
  // it isn't a mystery why it can't be chosen.
  const options = models;
  return (
    <>
      <div className="prepare-section">
      <div className="prepare-section-head">
        <span>Voice model</span>
        {modelsMeta && <span className="prepare-section-meta">{modelsMeta}</span>}
      </div>
      <div className="prepare-models" role="radiogroup" aria-label="Voice model">
        {!modelsLoaded && <p className="settings-loading">Loading…</p>}
        {options.map((m) => {
          const eng = engines.find((e) => e.id === m.id);
          const usable = isAvailable(m);
          const speaks = usable && modelSpeaks(m, eng, index, language);
          const mVoices = modelVoices(eng, index, m.id, language);
          const listenVoice = defaultVoice(mVoices, eng, m.id, own);
          const listenUrl = listenVoice ? voiceSample(m.id, listenVoice) : null;
          const checked = m.id === modelId;
          const tag = modelTag?.(m);
          const working = m.state === "downloading" || m.state === "starting" || m.state === "loading";
          const line = !usable
            ? unavailableLine(m)
            : !speaks
              ? `Doesn't speak ${language ? languageName(language) : "this language"}`
              : working
                ? stateText(m)
                : [modelNote?.(m), offNote(m)].filter(Boolean).join(" · ") || null;
          const confirming = confirmRemove === m.id;
          return (
            <div
              key={m.id}
              className={`prepare-model${checked ? " selected" : ""}${speaks ? "" : " unavailable"}`}
              data-model={m.id}
            >
              <label className="prepare-model-main">
                <Radio
                  name="prepare-model"
                  value={m.id}
                  checked={checked}
                  disabled={!speaks}
                  onChange={() => onChoose(m.id, null)}
                />
                <span className="prepare-model-text">
                  <span className="prepare-model-name">
                    {m.display_name}
                    {tag && <span className="prepare-model-tag">{tag}</span>}
                  </span>
                  <span className="prepare-model-desc" role={working ? "status" : undefined}>
                    {m.state === "downloading" && <ProgressRing fraction={(m.progress?.pct ?? 0) / 100} size={12} />}
                    {m.state === "error" && speaks ? (
                      <ErrorText as="span" role="note" title={m.error ?? undefined}>
                        Couldn't start{" "}
                        <Button variant="link" className="dl-link" onClick={() => void retry(m.id)}>
                          Try again
                        </Button>
                      </ErrorText>
                    ) : (
                      line
                    )}
                  </span>
                </span>
              </label>
              {speaks && listenUrl && !confirming && (
                <Button
                  size="sm"
                  pill
                  className="prepare-listen"
                  aria-label={`${playing === `m:${m.id}` ? "Stop" : "Listen to"} ${m.display_name}`}
                  onClick={() => play(`m:${m.id}`, listenUrl)}
                >
                  {playing === `m:${m.id}` ? <IconStop aria-hidden="true" /> : <IconPlay aria-hidden="true" />}
                  {playing === `m:${m.id}` ? "Stop" : "Listen"}
                </Button>
              )}
              {/* Always there (empty for Kokoro), so every Listen lines up. */}
              <span className="prepare-model-action-slot">{modelAction(m)}</span>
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
          <div className="prepare-favourite-list" role="group" aria-label="Favourites">
            {favouriteVoices.map((f) => voiceRow(f.engineId, f.voice, models.find((m) => m.id === f.engineId)?.display_name))}
          </div>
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
          <VoiceBrowser
            key={modelId}
            sections={sections}
            initialChip={chosenLabel}
            renderRow={(v) => voiceRow(modelId, v)}
            rowsClassName="prepare-voice-list"
          />
        </div>
      )}
    </>
  );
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
  const models = useModelsStore((s) => s.models);
  const downloadModel = useModelsStore((s) => s.download);
  const progress = useReaderStore((s) => s.synthesisProgress);
  const updateDoc = useReaderStore((s) => s.updateDocumentSettingsById);
  const enqueue = useReaderStore((s) => s.enqueueGeneration);

  // The books' shared language; null (every voice) when they differ.
  const language = all.every((d) => sameLanguage(d.language ?? "", doc.language ?? "")) ? (doc.language ?? null) : null;
  const fractionOf = (d: Document) => fractions?.[d.id] ?? progress[d.id]?.fraction ?? 0;
  // Books in progress: only the rest, unless the whole book is asked for.
  const anyStarted = all.some(canPrepareRest);
  const [scope, setScope] = useState<"rest" | "whole">("rest");
  const restOnly = (d: Document) => scope === "rest" && canPrepareRest(d);
  /** The part of the book (0-1) that isn't asked for. */
  const leftOut = (d: Document) => (restOnly(d) ? (d.reading_progress ?? 0) : 0);
  const fullS = all.reduce((n, d) => n + (remainingAudioSeconds(d.total_words, leftOut(d)) ?? 0), 0);
  /** How much of the book needs no making with its own voice. Which parts
   * are made isn't known here: in a book in progress they are taken to be
   * the ones already heard. */
  const doneOf = (d: Document) => Math.max(leftOut(d), fractionOf(d));
  const leftS = all.reduce((n, d) => n + (remainingAudioSeconds(d.total_words, doneOf(d)) ?? 0), 0);
  /** Audio a model would still have to make: what's left for books already
   * on it, all that was asked for for the others (switching starts over). */
  const audioFor = (id: string): number | null => {
    const n = all.reduce(
      (sum, d) => sum + (remainingAudioSeconds(d.total_words, d.engine_id === id ? doneOf(d) : leftOut(d)) ?? 0),
      0,
    );
    return n > 0 ? n : null;
  };
  const fractionDone = fullS > 0 ? 1 - leftS / fullS : 0;
  const [modelId, setModelId] = useState<string>(doc.engine_id || "kokoro");
  const [voiceId, setVoiceId] = useState<string | null>(doc.voice_id ?? null);
  const choose = useCallback((m: string, v: string | null) => {
    setModelId(m);
    setVoiceId(v);
  }, []);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const selected = models.find((m) => m.id === modelId);
  // Any model can be chosen, to hear its voices. One that is downloaded (or
  // downloading) can be prepared with: its engine starts when the book's
  // turn comes, and the book waits in the queue until then. One that isn't
  // has to be downloaded first.
  const needsDownload = !!selected && !selected.enabled;
  const ready = !!selected?.enabled && selected.state !== "error" && !!voiceId;
  const switching = all.some((d) => modelId !== d.engine_id || voiceId !== d.voice_id);
  const sameModel = all.every((d) => d.engine_id === doc.engine_id);
  const currentName = sameModel ? (models.find((m) => m.id === doc.engine_id)?.display_name ?? doc.engine_id) : null;

  // Many books take a while: closing the dialog stops before the next one.
  const closed = useRef(false);
  const close = () => {
    closed.current = true;
    onClose();
  };

  async function prepare() {
    if (!voiceId) return;
    setBusy(true);
    setError(null);
    try {
      for (const d of all) {
        if (closed.current) return;
        if (modelId !== d.engine_id || voiceId !== d.voice_id) await updateDoc(d.id, { engine_id: modelId, voice_id: voiceId });
        await enqueue(d.id, undefined, restOnly(d));
      }
      if (closed.current) return;
      onPrepared?.();
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  async function download(id: string) {
    setError(null);
    try {
      await downloadModel(id);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  /** A model's line: how long this book would take with it. */
  const modelNote = (m: VoiceModel): string | null => {
    const est = formatEstimate(prepareSeconds(audioFor(m.id), m));
    if (est) return `Ready in ${est}`;
    return audioFor(m.id) == null && all.every((d) => d.engine_id === m.id) && fullS > 0 ? "Already prepared" : null;
  };

  return (
    <Modal title="Prepare" label={all.length === 1 ? `Prepare ${doc.title}` : `Prepare ${all.length} books`} className="prepare-dialog" onClose={close}>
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

      {anyStarted && (
        <div className="prepare-section prepare-scope">
          <div className="prepare-section-head">
            <span>How much</span>
          </div>
          <SegmentedControl
            label="How much to prepare"
            value={scope}
            onChange={setScope}
            fill
            options={[
              [
                "rest",
                all.length === 1 && doc.reading_progress
                  ? `From where you are (${Math.round(doc.reading_progress * 100)}%)`
                  : "From where you are",
              ],
              ["whole", all.length === 1 ? "Whole book" : "Whole books"],
            ]}
          />
          {scope === "rest" && !all.every(canPrepareRest) && (
            <Hint>Books you haven’t started, or have finished, are prepared whole.</Hint>
          )}
        </div>
      )}

      <VoiceChooser
        language={language}
        modelId={modelId}
        voiceId={voiceId}
        onChoose={choose}
        own={doc}
        modelNote={modelNote}
        modelTag={(m) => (sameModel && m.id === doc.engine_id ? "current" : null)}
        modelsMeta="Times for this computer"
        onError={setError}
      />

      {switching && fractionDone > 0 && ready && (
        <p className="prepare-note">
          {currentName
            ? `The ${Math.round(fractionDone * 100)}% already prepared with ${currentName} will be prepared again with the new voice.`
            : "Audio already prepared in another voice will be prepared again with the new voice."}
        </p>
      )}
      {error && <ErrorText>{error}</ErrorText>}

      </div>
      <ModalFooter>
        <Button onClick={close}>
          Cancel
        </Button>
        {needsDownload ? (
          <Button variant="primary" className="settings-save" onClick={() => void download(modelId)}>
            {`Download ${selected?.display_name}${formatSize(selected?.download_mb) ? ` · ${formatSize(selected?.download_mb)}` : ""}`}
          </Button>
        ) : (
          <Button variant="primary" className="settings-save" disabled={!ready || busy} onClick={() => void prepare()}>
            {busy ? "Preparing…" : "Prepare"}
          </Button>
        )}
      </ModalFooter>
    </Modal>
  );
}
