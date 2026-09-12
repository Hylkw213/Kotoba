import { useState } from "react";
import { useReaderStore } from "../store/reader";
import { useAudioStore } from "../store/audio";
import { usePlayer } from "../player/PlayerContext";
import { ExportDialog } from "./ExportDialog";
import type { PlaybackState } from "../store/audio";

const SPEED_MIN = 0.8;
const SPEED_MAX = 3.0;
const SPEED_STEP = 0.1;
const WORDS_PER_MINUTE = 155;

const STATE_LABEL: Record<PlaybackState, string> = {
  idle: "Not started",
  loading: "Loading…",
  ready: "Ready",
  playing: "Playing",
  paused: "Paused",
  buffering: "Buffering — synthesizing…",
  seeking: "Seeking…",
  ended: "Finished",
};

function speedOptions(): number[] {
  const out: number[] = [];
  for (let s = SPEED_MIN; s <= SPEED_MAX + 1e-9; s += SPEED_STEP) {
    out.push(Math.round(s * 10) / 10);
  }
  return out;
}

function formatClock(totalSeconds: number): string {
  if (!Number.isFinite(totalSeconds) || totalSeconds < 0) return "--:--";
  const m = Math.floor(totalSeconds / 60);
  const s = Math.floor(totalSeconds % 60);
  return `${m}:${s.toString().padStart(2, "0")}`;
}

export function PlayerBar() {
  const player = usePlayer();
  const doc = useReaderStore((s) => s.currentDoc);
  const text = useReaderStore((s) => s.text);
  const chunks = useReaderStore((s) => s.chunks);
  const currentChapterId = useReaderStore((s) => s.currentChapterId);
  const engines = useReaderStore((s) => s.engines);

  const playbackState = useAudioStore((s) => s.playbackState);
  const currentChunkId = useAudioStore((s) => s.currentChunkId);

  const [exportOpen, setExportOpen] = useState(false);

  if (!doc || !player.isReady) {
    return (
      <div className="player-bar">
        <button disabled aria-label="Play">
          ▶
        </button>
        <span>{doc?.status === "extracting" ? "Extracting…" : "Loading…"}</span>
      </div>
    );
  }

  const currentChapter = text?.chapters.find((c) => c.id === currentChapterId) ?? text?.chapters[0];

  const currentChunkIndex = currentChunkId
    ? chunks.findIndex((c) => c.id === currentChunkId)
    : -1;
  const totalEstimateS = doc.total_words ? (doc.total_words / WORDS_PER_MINUTE) * 60 : 0;
  const progressFraction =
    chunks.length > 0 && currentChunkIndex >= 0 ? currentChunkIndex / chunks.length : 0;
  const elapsedEstimateS = totalEstimateS * progressFraction;

  const isPlaying = playbackState === "playing";
  const availableEngines = engines.filter((e) => e.availability !== "unreachable");
  const currentEngine = availableEngines.find((e) => e.id === doc.engine_id);

  return (
    <div className="player-bar">
      <button
        aria-label={isPlaying ? "Pause" : "Play"}
        className="player-bar-toggle"
        onClick={() => player.toggle()}
      >
        {isPlaying ? "⏸" : "▶"}
      </button>
      <button aria-label="Previous chapter" onClick={() => player.prevChapter()}>
        ⏮
      </button>
      <button aria-label="Next chapter" onClick={() => player.nextChapter()}>
        ⏭
      </button>

      <div className="player-bar-info">
        <span className="player-bar-chapter">{currentChapter?.title ?? doc.title}</span>
        <span className="player-bar-time">
          {formatClock(elapsedEstimateS)} / {formatClock(totalEstimateS)}
        </span>
      </div>

      <span className={`player-bar-state state-${playbackState}`}>{STATE_LABEL[playbackState]}</span>

      <label className="player-bar-speed">
        Speed
        <select
          value={doc.speed}
          onChange={(e) => void player.setSpeed(Number(e.target.value))}
        >
          {speedOptions().map((s) => (
            <option key={s} value={s}>
              {s.toFixed(1)}×
            </option>
          ))}
        </select>
      </label>

      {availableEngines.length > 0 && (
        <label className="player-bar-engine">
          Engine
          <select
            value={doc.engine_id ?? ""}
            onChange={(e) => {
              const engine = availableEngines.find((en) => en.id === e.target.value);
              if (engine) void player.setEngineVoice(engine.id, engine.default_voice);
            }}
          >
            {doc.engine_id == null && <option value="">(default)</option>}
            {availableEngines.map((e) => (
              <option key={e.id} value={e.id}>
                {e.display_name}
              </option>
            ))}
          </select>
        </label>
      )}

      {currentEngine && currentEngine.voices.length > 0 && (
        <label className="player-bar-voice">
          Voice
          <select
            value={doc.voice_id ?? ""}
            onChange={(e) => void player.setEngineVoice(currentEngine.id, e.target.value)}
          >
            {currentEngine.voices.map((v) => (
              <option key={v.id} value={v.id}>
                {v.name}
              </option>
            ))}
          </select>
        </label>
      )}

      <button
        className="player-bar-export"
        aria-label="Export audiobook"
        onClick={() => setExportOpen(true)}
      >
        Export
      </button>

      {exportOpen && <ExportDialog onClose={() => setExportOpen(false)} />}
    </div>
  );
}
