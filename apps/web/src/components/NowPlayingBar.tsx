import { useEffect, useRef, useState } from "react";
import { ApiError, docCoverUrl, postPhoneCommand } from "../api/client";
import type { ConnectCommand } from "../api/types";
import {
  STALE_PLAYING_MS,
  isStale,
  phoneName,
  useConnectStore,
  type NowPlayingReceived,
} from "../connect/connectStore";
import { formatSpeedValue, speedSteps } from "../player/constants";
import { CoverThumb } from "./CoverThumb";
import { DevicesButton, PhoneGlyph } from "./DevicesButton";
import {
  NextChapterGlyph,
  PauseGlyph,
  PlayGlyph,
  PrevChapterGlyph,
  SkipBackGlyph,
  SkipForwardGlyph,
} from "./playerIcons";
import { useReaderStore } from "../store/reader";
import { skipBackS, skipForwardS } from "../player/skipIntervals";
import "../player.css";
import "./nowPlaying.css";

export { STALE_PLAYING_MS, isStale };
export type { NowPlayingReceived };

/** Where playback is right now: the reported position plus, while playing,
 * the time since receipt scaled by speed (clamped to the duration). */
export function interpolatePositionMs(r: NowPlayingReceived, now: number): number {
  const { state } = r;
  let pos = state.position_ms;
  if (state.playing) pos += Math.max(0, now - r.receivedAt) * (state.speed > 0 ? state.speed : 1);
  if (state.duration_ms != null) pos = Math.min(pos, state.duration_ms);
  return Math.max(0, pos);
}

export function formatClock(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const ss = String(s).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

/** Live "what is the phone playing": the Connect store (GET once + SSE
 * `now_playing`, see `useConnectSync`). Null when nothing is loaded on the
 * phone (or a playing state went stale). */
export function useNowPlaying(): NowPlayingReceived | null {
  const received = useConnectStore((s) => s.phone);
  const [, setTick] = useState(0);
  // Re-evaluate staleness (a phone that vanished stops sending updates).
  const playing = received?.state.playing ?? false;
  useEffect(() => {
    if (!playing) return;
    const id = setInterval(() => setTick((t) => t + 1), 2000);
    return () => clearInterval(id);
  }, [playing]);

  if (!received || isStale(received, Date.now())) return null;
  return received;
}

function speedChoices(current: number): number[] {
  const out = speedSteps();
  const cur = Math.round(current * 100) / 100;
  if (cur > 0 && !out.includes(cur)) out.push(cur);
  return out.sort((a, b) => a - b);
}

const MESSAGE_MS = 4000;

export function NowPlayingBar({
  received,
  onOpen,
  compact = false,
  onPlayHere,
}: {
  received: NowPlayingReceived;
  onOpen: (docId: string) => void;
  /** Slim one-row strip for when the desktop's own player is also showing. */
  compact?: boolean;
  /** "Play here": continue the phone's book on this computer
   * (`PlayerApi.transferHere`). The button is hidden without it. */
  onPlayHere?: () => Promise<boolean>;
  /** Unused here (the devices menu lives in the player bar); kept so the host's props still fit. */
  onPickPhone?: unknown;
  current?: unknown;
}) {
  const { state } = received;
  const remote = useConnectStore((s) => s.remote);
  const skipBack = useReaderStore((s) => skipBackS(s.settings));
  const skipForward = useReaderStore((s) => skipForwardS(s.settings));
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    setNow(Date.now());
    if (!state.playing) return;
    const id = setInterval(() => setNow(Date.now()), 500);
    return () => clearInterval(id);
  }, [received, state.playing]);

  // Inline "Phone not connected" and the like: short, never a modal.
  const [message, setMessage] = useState<string | null>(null);
  const messageTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (messageTimer.current) clearTimeout(messageTimer.current);
    },
    [],
  );
  function flash(text: string): void {
    setMessage(text);
    if (messageTimer.current) clearTimeout(messageTimer.current);
    messageTimer.current = setTimeout(() => setMessage(null), MESSAGE_MS);
  }
  /** Sends a command to the phone; the bar updates from the state the phone
   * reports next (not optimistically). */
  async function send(cmd: ConnectCommand): Promise<void> {
    try {
      await postPhoneCommand(cmd);
      setMessage(null);
    } catch (err) {
      flash(err instanceof ApiError && err.status === 409 ? "Phone not connected" : "Couldn’t reach the phone");
    }
  }

  // The thumb stays where it was dropped until the phone reports back.
  const [scrub, setScrub] = useState<number | null>(null);
  const [held, setHeld] = useState<{ ms: number; for: NowPlayingReceived } | null>(null);
  const reported = held && held.for === received ? held.ms : null;

  const pos = interpolatePositionMs(received, now);
  const dur = state.duration_ms;
  const shownMs = scrub ?? reported ?? pos;
  const pct = dur && dur > 0 ? Math.min(100, (shownMs / dur) * 100) : 0;
  const device = phoneName(received, remote);
  const docId = state.doc_id;
  const speed = state.speed > 0 ? state.speed : 1;

  function commitScrub(): void {
    if (scrub === null) return;
    const ms = scrub;
    setHeld({ ms, for: received });
    setScrub(null);
    void send({ action: "seek", position_ms: Math.round(ms) });
  }

  const cover = (
    <button type="button" className="np-cover" aria-label={`Open ${state.title ?? "book"}`} tabIndex={docId ? 0 : -1} disabled={!docId} onClick={() => docId && onOpen(docId)}>
      {docId ? <CoverThumb docId={docId} src={docCoverUrl(docId)} hasCover /> : <span className="np-cover-blank" />}
    </button>
  );
  const deviceLine = message ? (
    <span className="now-playing-device now-playing-message" role="status">
      {message}
    </span>
  ) : (
    <span className="now-playing-device">
      <PhoneGlyph size={12} className="now-playing-phone" />
      <span className="now-playing-device-text">
        {state.playing ? "Playing" : "Paused"} on {device}
      </span>
    </span>
  );
  const playHere = onPlayHere && (
    <button
      type="button"
      className="now-playing-here"
      onClick={() => {
        void onPlayHere().then((ok) => {
          if (!ok) flash("Nothing to play here yet");
        });
      }}
    >
      Play here
    </button>
  );
  const toggle = (
    <button
      type="button"
      className="np-toggle"
      aria-label={state.playing ? "Pause" : "Play"}
      onClick={() => void send({ action: state.playing ? "pause" : "play" })}
    >
      {state.playing ? <PauseGlyph size={compact ? 14 : 16} /> : <PlayGlyph size={compact ? 14 : 16} />}
    </button>
  );
  const titleEl = (
    <>
      {state.title ?? "Untitled"}
      {!compact && state.chapter_title && <span className="now-playing-chapter"> · {state.chapter_title}</span>}
    </>
  );

  if (compact) {
    return (
      <div className="now-playing now-playing-compact" role="region" aria-label="Playing on another device" data-testid="now-playing">
        {cover}
        <div className="now-playing-strip-text">
          {message ? (
            deviceLine
          ) : (
            <>
              {deviceLine}
              <span className="now-playing-sep" aria-hidden="true">
                ·
              </span>
              {docId ? (
                <button type="button" className="np-title" onClick={() => onOpen(docId)}>
                  {titleEl}
                </button>
              ) : (
                <span className="np-title">{titleEl}</span>
              )}
            </>
          )}
        </div>
        <div className="now-playing-actions">
          {toggle}
          {playHere}
        </div>
      </div>
    );
  }

  return (
    <div className="now-playing" role="region" aria-label="Playing on another device" data-testid="now-playing">
      {cover}
      <div className="now-playing-text">
        {deviceLine}
        {docId ? (
          <button type="button" className="np-title" onClick={() => onOpen(docId)}>
            {titleEl}
          </button>
        ) : (
          <span className="np-title">{titleEl}</span>
        )}
      </div>

      <div className="now-playing-center">
        <div className="now-playing-transport">
          <button type="button" className="np-btn" aria-label="Previous chapter" title="Previous chapter" onClick={() => void send({ action: "chapter", delta: -1 })}>
            <PrevChapterGlyph />
          </button>
          <button type="button" className="np-btn" aria-label={`Back ${skipBack} seconds`} title={`Back ${skipBack} seconds`} onClick={() => void send({ action: "skip", delta_ms: -skipBack * 1000 })}>
            <SkipBackGlyph seconds={skipBack} />
          </button>
          {toggle}
          <button type="button" className="np-btn" aria-label={`Forward ${skipForward} seconds`} title={`Forward ${skipForward} seconds`} onClick={() => void send({ action: "skip", delta_ms: skipForward * 1000 })}>
            <SkipForwardGlyph seconds={skipForward} />
          </button>
          <button type="button" className="np-btn" aria-label="Next chapter" title="Next chapter" onClick={() => void send({ action: "chapter", delta: 1 })}>
            <NextChapterGlyph />
          </button>
        </div>
        <div className="now-playing-progress">
          <span className="now-playing-time">{formatClock(shownMs)}</span>
          <div
            className={`player-bar-scrub now-playing-scrub${scrub !== null ? " dragging" : ""}`}
            style={{ "--pct": `${pct}%` } as React.CSSProperties}
          >
            <span className="player-bar-fill" aria-hidden="true" />
            <span className="player-bar-knob" aria-hidden="true" />
            <input
              type="range"
              className="player-range"
              aria-label="Phone playback position"
              aria-valuetext={`${formatClock(shownMs)}${dur != null ? ` of ${formatClock(dur)}` : ""}`}
              min={0}
              max={dur && dur > 0 ? dur : 1}
              step={1000}
              disabled={!dur}
              value={Math.min(Math.round(shownMs), dur ?? 1)}
              onChange={(e) => setScrub(Number(e.target.value))}
              onPointerUp={commitScrub}
              onKeyUp={commitScrub}
              onBlur={commitScrub}
            />
          </div>
          <span className="now-playing-time">{dur != null ? formatClock(dur) : ""}</span>
        </div>
      </div>

      <div className="now-playing-actions">
        <select
          className="np-speed"
          aria-label="Phone playback speed"
          title="Playback speed"
          value={Math.round(speed * 100) / 100}
          onChange={(e) => void send({ action: "speed", speed: Number(e.target.value) })}
        >
          {speedChoices(speed).map((s) => (
            <option key={s} value={s}>
              {formatSpeedValue(s)}×
            </option>
          ))}
        </select>
        <DevicesButton
          current="phone"
          phoneName={device}
          phoneConnected={remote.connected}
          onPickDesktop={async () => (onPlayHere ? onPlayHere() : false)}
          onPickPhone={async () => true}
          playing={state.playing}
          onStopPhone={() => void send({ action: "stop" })}
        />
        {playHere}
      </div>
    </div>
  );
}
