import { useEffect, useRef, useState } from "react";
import { useReaderStore } from "../store/reader";
import * as api from "../api/client";
import type { Engine, EngineVoice } from "../api/types";
import { useEscapeToClose } from "../lib/useEscapeToClose";
import { useModalFocus } from "../lib/useModalFocus";
import { groupVoicesByLanguage, orderLanguageLabels } from "./EngineVoicePicker";
import { IconClose, IconPlay, IconStop, IconPlus } from "./modalIcons";

const MIN_BLEND = 2;
const MAX_BLEND = 4;

function errText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/** "0.5 MB" for a pack size, "" when unknown. Exported for tests. */
export function formatSize(bytes: number | null | undefined): string {
  if (!bytes || bytes <= 0) return "";
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

/** Weight percentages (rounded) for display; empty/zero-sum -> zeros. */
export function percentages(weights: number[]): number[] {
  const sum = weights.reduce((a, b) => a + b, 0);
  return weights.map((w) => (sum > 0 ? Math.round((w / sum) * 100) : 0));
}

/** Voice manager dialog: download/delete preset voices (grouped by
 * language) and create/delete named blends. Mutations go through the api,
 * then `loadEngines()` refetches `GET /api/engines` (the api also pushes an
 * `engine.status` SSE event, which the store already applies). Hidden
 * per-engine unless `supports_voice_management`; blend creation hidden
 * unless `supports_blends`. */
export function VoiceManager({ onClose }: { onClose: () => void }) {
  const engines = useReaderStore((s) => s.engines);
  const loadEngines = useReaderStore((s) => s.loadEngines);
  const managed = engines.filter((e) => e.supports_voice_management);

  const [busyId, setBusyId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [previewKey, setPreviewKey] = useState<string | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);

  useEscapeToClose(onClose);
  const modalRef = useModalFocus<HTMLDivElement>();

  useEffect(() => {
    return () => {
      if (audioRef.current) {
        audioRef.current.pause();
        audioRef.current.src = "";
        audioRef.current = null;
      }
    };
  }, []);

  async function mutate(key: string, fn: () => Promise<unknown>): Promise<boolean> {
    setBusyId(key);
    setError(null);
    try {
      await fn();
      await loadEngines();
      return true;
    } catch (err) {
      setError(errText(err));
      return false;
    } finally {
      setBusyId(null);
    }
  }

  function togglePreview(engineId: string, voiceId: string): void {
    const key = `${engineId}:${voiceId}`;
    if (!audioRef.current) {
      audioRef.current = new Audio();
      audioRef.current.addEventListener("ended", () => setPreviewKey(null));
    }
    const audio = audioRef.current;
    if (previewKey === key) {
      audio.pause();
      setPreviewKey(null);
      return;
    }
    audio.src = api.enginePreviewUrl(engineId, voiceId);
    void audio.play().catch(() => setPreviewKey(null));
    setPreviewKey(key);
  }

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div
        ref={modalRef}
        className="modal voice-picker voice-manager"
        role="dialog"
        aria-modal="true"
        aria-label="Voices"
        tabIndex={-1}
        onClick={(e) => e.stopPropagation()}
      >
        <div className="modal-header">
          <h2>Voices</h2>
          <button className="modal-close" aria-label="Close" onClick={onClose}><IconClose /></button>
        </div>
        <div className="voice-picker-body">
          {managed.length === 0 && (
            <p className="voice-picker-empty">No engine supports voice management.</p>
          )}
          {error && (
            <div className="settings-error" role="alert">
              {error}
            </div>
          )}
          {managed.map((engine) => (
            <EngineVoices
              key={engine.id}
              engine={engine}
              showTitle={managed.length > 1}
              busyId={busyId}
              previewKey={previewKey}
              onPreview={togglePreview}
              onInstall={(v) => mutate(v.id, () => api.installVoice(engine.id, v.id))}
              onDelete={(v) => mutate(v.id, () => api.deleteVoice(engine.id, v.id))}
              onCreateBlend={(name, comps) =>
                mutate("__blend__", () => api.createBlend(engine.id, name, comps))
              }
            />
          ))}
        </div>
      </div>
    </div>
  );
}

function EngineVoices({
  engine,
  showTitle,
  busyId,
  previewKey,
  onPreview,
  onInstall,
  onDelete,
  onCreateBlend,
}: {
  engine: Engine;
  showTitle: boolean;
  busyId: string | null;
  previewKey: string | null;
  onPreview: (engineId: string, voiceId: string) => void;
  onInstall: (v: EngineVoice) => Promise<boolean>;
  onDelete: (v: EngineVoice) => Promise<boolean>;
  onCreateBlend: (name: string, comps: { voice: string; weight: number }[]) => Promise<boolean>;
}) {
  const presets = engine.voices.filter((v) => !v.blend);
  const blends = engine.voices.filter((v) => v.blend);
  const groups = groupVoicesByLanguage(presets);
  const labels = orderLanguageLabels(Array.from(groups.keys()), "American English");

  function row(v: EngineVoice) {
    const installed = v.installed !== false;
    const busy = busyId === v.id;
    const size = formatSize(v.size_bytes);
    return (
      <div className="voice-row voice-manager-row" key={v.id}>
        {installed ? (
          <button
            type="button"
            className="voice-row-preview"
            aria-label={`Preview ${v.name}`}
            onClick={() => onPreview(engine.id, v.id)}
          >
            {previewKey === `${engine.id}:${v.id}` ? <IconStop /> : <IconPlay />}
          </button>
        ) : (
          <span className="voice-row-preview" aria-hidden="true" />
        )}
        <span className="voice-manager-name">
          <span className="voice-row-name">{v.name}</span>
          {v.gender && <span className="voice-row-gender">{v.gender}</span>}
          {size && <span className="voice-row-description">{size}</span>}
        </span>
        {!installed && (
          <button
            type="button"
            className="voice-manager-action"
            aria-label={`Download ${v.name}`}
            disabled={busy}
            onClick={() => void onInstall(v)}
          >
            {busy ? "Downloading…" : "Download"}
          </button>
        )}
        {installed && v.removable !== false && (
          <button
            type="button"
            className="voice-manager-action"
            aria-label={`Delete ${v.name}`}
            disabled={busy}
            onClick={() => void onDelete(v)}
          >
            {busy ? "Deleting…" : "Delete"}
          </button>
        )}
      </div>
    );
  }

  return (
    <div className="voice-manager-engine">
      {showTitle && <h3 className="voice-manager-title">{engine.display_name}</h3>}
      {labels.map((label) => {
        const vs = groups.get(label) ?? [];
        return (
          <div key={label} className="voice-manager-group">
            <div className="voice-manager-group-name">{label}</div>
            {vs.map(row)}
          </div>
        );
      })}
      {engine.supports_blends && (
        <div className="voice-manager-group">
          <div className="voice-manager-group-name">Blends</div>
          {blends.length === 0 && <p className="voice-picker-empty">No blends yet.</p>}
          {blends.map((b) => (
            <div className="voice-row voice-manager-row" key={b.id}>
              <button
                type="button"
                className="voice-row-preview"
                aria-label={`Preview ${b.name}`}
                onClick={() => onPreview(engine.id, b.id)}
              >
                {previewKey === `${engine.id}:${b.id}` ? <IconStop /> : <IconPlay />}
              </button>
              <span className="voice-manager-name">
                <span className="voice-row-name">{b.name}</span>
                {b.description && <span className="voice-row-description">{b.description}</span>}
              </span>
              <button
                type="button"
                className="voice-manager-action"
                aria-label={`Delete ${b.name}`}
                disabled={busyId === b.id}
                onClick={() => void onDelete(b)}
              >
                Delete
              </button>
            </div>
          ))}
          <BlendForm
            presets={presets}
            busy={busyId === "__blend__"}
            onCreate={onCreateBlend}
          />
        </div>
      )}
    </div>
  );
}

function BlendForm({
  presets,
  busy,
  onCreate,
}: {
  presets: EngineVoice[];
  busy: boolean;
  onCreate: (name: string, comps: { voice: string; weight: number }[]) => Promise<boolean>;
}) {
  const [name, setName] = useState("");
  const [rows, setRows] = useState<{ voice: string; weight: number }[]>(() => [
    { voice: presets[0]?.id ?? "", weight: 50 },
    { voice: presets[1]?.id ?? "", weight: 50 },
  ]);
  const pcts = percentages(rows.map((r) => r.weight));

  function update(i: number, patch: Partial<{ voice: string; weight: number }>) {
    setRows((rs) => rs.map((r, j) => (j === i ? { ...r, ...patch } : r)));
  }

  const distinct = new Set(rows.map((r) => r.voice)).size === rows.length;
  const valid = name.trim().length > 0 && rows.every((r) => r.voice && r.weight > 0) && distinct;

  async function submit() {
    const ok = await onCreate(
      name.trim(),
      rows.map((r) => ({ voice: r.voice, weight: r.weight })),
    );
    if (ok) setName("");
  }

  return (
    <div className="blend-form">
      {rows.map((r, i) => (
        <div className="blend-form-row" key={i}>
          <select
            aria-label={`Blend voice ${i + 1}`}
            className="settings-speed-select"
            value={r.voice}
            onChange={(e) => update(i, { voice: e.target.value })}
          >
            {presets.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
          <input
            type="range"
            min={1}
            max={100}
            aria-label={`Blend weight ${i + 1}`}
            value={r.weight}
            onChange={(e) => update(i, { weight: Number(e.target.value) })}
          />
          <span className="blend-form-pct" data-testid="blend-pct">
            {pcts[i]}%
          </span>
          {rows.length > MIN_BLEND && (
            <button
              type="button"
              className="voice-manager-action"
              aria-label={`Remove blend voice ${i + 1}`}
              onClick={() => setRows((rs) => rs.filter((_, j) => j !== i))}
            >
              <IconClose />
            </button>
          )}
        </div>
      ))}
      {rows.length < MAX_BLEND && (
        <button
          type="button"
          className="voice-manager-action"
          onClick={() =>
            setRows((rs) => [
              ...rs,
              { voice: presets.find((p) => !rs.some((r) => r.voice === p.id))?.id ?? "", weight: 50 },
            ])
          }
        >
          <IconPlus />
          Add voice
        </button>
      )}
      <div className="blend-form-row">
        <input
          type="text"
          className="blend-form-name"
          placeholder="Blend name"
          aria-label="Blend name"
          maxLength={60}
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
        <button
          type="button"
          className="settings-save blend-form-create"
          disabled={!valid || busy}
          onClick={() => void submit()}
        >
          {busy ? "Creating…" : "Create blend"}
        </button>
      </div>
    </div>
  );
}
