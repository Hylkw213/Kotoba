import { useCallback, useEffect, useRef, useState } from "react";
import { usePlayer } from "../player/PlayerContext";
import { useAudioStore } from "../store/audio";
import { useReaderStore } from "../store/reader";
import { endListeningSession } from "../player/hooks/useListeningSessions";
import { chapterPosition } from "../player/sleepPosition";
import {
  afterSleepTimer,
  endOfChapterTimer,
  isSleepActive,
  offSleepTimer,
  tickSleepTimer,
  type SleepTimerState,
} from "../player/sleepTimer";
import { TimerGlyph } from "./playerIcons";

/** Desktop presets, minutes. Not the phone's sleep-timer list: at a computer
 * you stop after a chapter or a block of time, not as you fall asleep. */
export const STOP_TIMER_MINUTES: readonly number[] = [15, 30, 45, 60, 90, 120];

/** "15 min", "1 hr", "1½ hr", "2 hr". */
export function formatPreset(minutes: number): string {
  if (minutes < 60) return `${minutes} min`;
  const h = Math.floor(minutes / 60);
  return `${h}${minutes % 60 === 30 ? "½" : ""} hr`;
}

/** How often an active timer is evaluated. */
export const SLEEP_TICK_MS = 250;

/** "12:04", "1:02:04". */
export function formatSleepRemaining(ms: number): string {
  const total = Math.max(0, Math.ceil(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const ss = String(s).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

/** Position / chapter end (base-speed media ms) from the live stores. */
function readChapterPosition(chapterId: string | null) {
  const r = useReaderStore.getState();
  const a = useAudioStore.getState();
  const idx = a.currentChunkId
    ? r.chunks.findIndex((c) => c.id === a.currentChunkId)
    : -1;
  return chapterPosition(
    r.chunks,
    a.chunkDurationsS,
    r.currentDoc?.total_words ?? 0,
    idx,
    a.positionOffsetS,
    chapterId ?? r.currentChapterId,
  );
}

/** The player bar's stop timer (the desktop's take on the phone's sleep
 * timer): a stopwatch button; the popover picks "End of chapter", a length
 * of time, or Cancel timer. While active the button shows the time left.
 * Unlike the phone, using the app does not extend it: you set it to stop. */
export function SleepTimerControl() {
  const player = usePlayer();
  const playerRef = useRef(player);
  playerRef.current = player;

  const [open, setOpen] = useState(false);
  const [timer, setTimer] = useState<SleepTimerState>(offSleepTimer());
  const [label, setLabel] = useState<string | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);
  const timerRef = useRef(timer);
  timerRef.current = timer;
  // The chapter an end-of-chapter timer is aiming at.
  const targetChapterRef = useRef<string | null>(null);
  // Chunk index seen at the previous evaluation (-1 = none).
  const lastIdxRef = useRef(-1);
  const fadedRef = useRef(false);

  const restoreVolume = useCallback(() => {
    if (!fadedRef.current) return;
    fadedRef.current = false;
    playerRef.current.setFadeGain(1);
  }, []);

  const apply = useCallback(
    (next: SleepTimerState) => {
      timerRef.current = next;
      setTimer(next);
      if (!isSleepActive(next)) {
        setLabel(null);
        restoreVolume();
      }
    },
    [restoreVolume],
  );

  const start = (minutes: number | "chapter" | "off") => {
    setOpen(false);
    if (minutes === "off") return apply(offSleepTimer());
    if (minutes === "chapter") {
      const pos = readChapterPosition(null);
      if (!pos) return;
      targetChapterRef.current = pos.chapterId;
      const cur = useAudioStore.getState().currentChunkId;
      lastIdxRef.current = cur
        ? useReaderStore.getState().chunks.findIndex((c) => c.id === cur)
        : -1;
      setLabel("End of ch.");
      return apply(endOfChapterTimer(pos.endS * 1000));
    }
    const ms = minutes * 60_000;
    setLabel(formatSleepRemaining(ms));
    apply(afterSleepTimer(ms, Date.now()));
  };

  const active = isSleepActive(timer);
  const mode = timer.mode;

  // Evaluate an active timer: on a 250 ms tick, and immediately whenever the
  // playing chunk changes (so an end-of-chapter timer pauses at the boundary
  // before the next chapter's first chunk gets going).
  useEffect(() => {
    if (!active) return;
    const evaluate = () => {
      let state = timerRef.current;
      const now = Date.now();
      let posMs = 0;
      let crossed = false;
      if (state.mode === "endOfChapter") {
        const r = useReaderStore.getState();
        const a = useAudioStore.getState();
        const idx = a.currentChunkId
          ? r.chunks.findIndex((c) => c.id === a.currentChunkId)
          : -1;
        const target = targetChapterRef.current;
        if (idx >= 0 && target && r.chunks[idx].chapter_id !== target) {
          let lastTarget = -1;
          r.chunks.forEach((c, i) => {
            if (c.chapter_id === target) lastTarget = i;
          });
          // Natural advance: we were on the target's last chunk and playback
          // moved on. Anything else is the user jumping: re-aim.
          if (lastTarget >= 0 && idx > lastTarget && lastIdxRef.current === lastTarget)
            crossed = true;
          else targetChapterRef.current = r.chunks[idx].chapter_id;
        }
        lastIdxRef.current = idx;
        if (!crossed) {
          const pos = readChapterPosition(targetChapterRef.current);
          if (!pos) return;
          if (pos.chapterId !== targetChapterRef.current)
            targetChapterRef.current = pos.chapterId;
          // Durations fill in as chapters get synthesized: keep the end fresh.
          state = { ...state, chapterEndMs: pos.endS * 1000 };
          timerRef.current = state;
          posMs = pos.positionS * 1000;
        }
      }
      const speed = useReaderStore.getState().currentDoc?.speed ?? 1;
      const tick = crossed
        ? { expired: true, remaining: 0, volume: 0 }
        : tickSleepTimer(state, now, posMs, speed);
      if (tick.expired) {
        playerRef.current.pause();
        restoreVolume();
        endListeningSession();
        apply(offSleepTimer());
        return;
      }
      if (state.mode === "duration" && tick.remaining != null)
        setLabel(formatSleepRemaining(tick.remaining));
      if (tick.volume < 1) {
        fadedRef.current = true;
        playerRef.current.setFadeGain(tick.volume);
      } else {
        restoreVolume();
      }
    };
    const id = setInterval(evaluate, SLEEP_TICK_MS);
    const unsub =
      mode === "endOfChapter"
        ? useAudioStore.subscribe((s, prev) => {
            if (s.currentChunkId !== prev.currentChunkId) evaluate();
          })
        : undefined;
    return () => {
      clearInterval(id);
      unsub?.();
    };
  }, [active, mode, apply, restoreVolume]);

  // Never leave the volume faded if the bar goes away.
  useEffect(() => restoreVolume, [restoreVolume]);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node))
        setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div className="player-bar-speed-wrap" ref={rootRef}>
      <button
        type="button"
        className={`player-bar-icon player-bar-sleep${active ? " active" : ""}`}
        aria-label={active ? `Stop timer, ${label ?? ""}` : "Stop timer"}
        title="Stop playing after…"
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen((o) => !o)}
      >
        <TimerGlyph />
        {active && <span className="player-bar-sleep-time">{label}</span>}
      </button>
      {open && (
        <div
          className="player-bar-popover player-bar-sleep-popover"
          role="dialog"
          aria-label="Stop playing after"
        >
          <div className="player-bar-sleep-heading">Stop playing after</div>
          <button
            type="button"
            className="player-bar-menu-item"
            aria-pressed={timer.mode === "endOfChapter"}
            onClick={() => start("chapter")}
          >
            End of chapter
          </button>
          {STOP_TIMER_MINUTES.map((m) => (
            <button
              key={m}
              type="button"
              className="player-bar-menu-item"
              aria-pressed={
                timer.mode === "duration" && timer.durationMs === m * 60_000
              }
              onClick={() => start(m)}
            >
              {formatPreset(m)}
            </button>
          ))}
          {active && (
            <button
              type="button"
              className="player-bar-menu-item"
              onClick={() => start("off")}
            >
              Cancel timer
            </button>
          )}
        </div>
      )}
    </div>
  );
}
