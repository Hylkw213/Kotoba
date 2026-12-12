/** Settings > Voices > "Voice models" (ADR 0038): Kokoro, always on, and
 * the voice models the user can download and turn on (Kitten TTS, Zonos 3,
 * VoxCPM2). Each row says what the model is good at, how big the download
 * is and how fast it prepares audio on this computer; downloading shows
 * live progress (`models.changed` SSE, store/models.ts). */
import { useEffect, useState } from "react";
import type { VoiceModel } from "../api/types";
import { formatSize, speedLabel } from "../lib/prepareEstimate";
import { useModelsStore } from "../store/models";

function statusText(m: VoiceModel): string {
  switch (m.state) {
    case "downloading": {
      const pct = Math.round(m.progress?.pct ?? 0);
      return `Downloading… ${pct}%`;
    }
    case "starting":
      return "Starting…";
    case "loading":
      return m.downloaded ? "Getting ready…" : "Downloading…";
    case "ready":
      return m.optional ? "On" : "Always on";
    case "error":
      return "Couldn't start";
    default:
      return m.downloaded ? "Off (downloaded)" : "Not downloaded";
  }
}

function details(m: VoiceModel): string {
  const parts: string[] = [];
  const size = m.downloaded ? formatSize(m.on_disk_mb) : formatSize(m.download_mb);
  if (size) parts.push(m.downloaded ? `${size} on disk` : `${size} download`);
  const speed = speedLabel(m);
  if (speed) parts.push(speed);
  if (m.languages.length > 0) parts.push(`${m.languages.length} ${m.languages.length === 1 ? "language" : "languages"}`);
  return parts.join(" · ");
}

export function VoiceModelRow({ model }: { model: VoiceModel }) {
  const setEnabled = useModelsStore((s) => s.setEnabled);
  const removeDownload = useModelsStore((s) => s.removeDownload);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirmRemove, setConfirmRemove] = useState(false);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  const m = model;
  const working = m.state === "downloading" || m.state === "starting" || m.state === "loading";
  return (
    <div className="voice-model-row" data-model={m.id} data-state={m.state}>
      <div className="voice-model-text">
        <div className="voice-model-name">
          {m.display_name}
          <span className={`voice-model-status voice-model-status-${m.state}`} role="status">
            {statusText(m)}
          </span>
        </div>
        {m.description && <p className="settings-desc">{m.description}</p>}
        <p className="voice-model-details">{details(m)}</p>
        {m.state === "downloading" && (
          <div
            className="voice-model-progress"
            role="progressbar"
            aria-label={`Downloading ${m.display_name}`}
            aria-valuemin={0}
            aria-valuemax={100}
            aria-valuenow={Math.round(m.progress?.pct ?? 0)}
          >
            <div className="voice-model-progress-fill" style={{ width: `${Math.round(m.progress?.pct ?? 0)}%` }} />
          </div>
        )}
        {m.state === "error" && m.error && <p className="voice-model-error">{m.error}</p>}
        {error && <p className="voice-model-error">{error}</p>}
      </div>
      {m.optional && (
        <div className="voice-model-actions">
          {confirmRemove ? (
            <>
              <span className="voice-model-confirm">Delete the download?</span>
              <button
                type="button"
                className="settings-voice-button"
                disabled={busy}
                onClick={() => void run(() => removeDownload(m.id)).then(() => setConfirmRemove(false))}
              >
                Delete
              </button>
              <button type="button" className="settings-voice-button" onClick={() => setConfirmRemove(false)}>
                Keep
              </button>
            </>
          ) : (
            <>
              {!m.enabled && (
                <button
                  type="button"
                  className="settings-voice-button"
                  disabled={busy}
                  onClick={() => void run(() => setEnabled(m.id, true))}
                >
                  {m.downloaded ? "Turn on" : "Download"}
                </button>
              )}
              {m.enabled && (
                <button
                  type="button"
                  className="settings-voice-button"
                  disabled={busy}
                  onClick={() => void run(() => setEnabled(m.id, false))}
                >
                  {working && !m.downloaded ? "Cancel" : "Turn off"}
                </button>
              )}
              {m.state === "error" && (
                <button
                  type="button"
                  className="settings-voice-button"
                  disabled={busy}
                  onClick={() =>
                    void run(async () => {
                      await setEnabled(m.id, false);
                      await setEnabled(m.id, true);
                    })
                  }
                >
                  Try again
                </button>
              )}
              {m.downloaded && !working && (
                <button
                  type="button"
                  className="settings-voice-button"
                  disabled={busy}
                  onClick={() => setConfirmRemove(true)}
                >
                  Remove download
                </button>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}

export function VoiceModelsSetting() {
  const models = useModelsStore((s) => s.models);
  const loaded = useModelsStore((s) => s.loaded);
  const load = useModelsStore((s) => s.load);
  // Always fetch afresh on open: live updates (`models.changed`) can be
  // missed while the events connection reconnects (an api restart).
  useEffect(() => {
    void load();
  }, [load]);

  if (!loaded) return <p className="settings-loading">Loading…</p>;
  if (models.length === 0) return null;
  const cpu = models[0]?.device === "cpu";
  const hasVox = models.some((m) => m.id === "voxcpm");
  return (
    <div className="voice-models" aria-label="Voice models">
      {models.map((m) => (
        <VoiceModelRow key={m.id} model={m} />
      ))}
      {cpu && !hasVox && models.some((m) => m.optional) && (
        <p className="settings-status">
          VoxCPM2, the most natural of the voice models, needs a graphics card, so it isn't offered on this computer.
        </p>
      )}
    </div>
  );
}
