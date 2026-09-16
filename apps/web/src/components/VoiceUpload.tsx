import { useEffect, useRef, useState } from "react";
import { useReaderStore } from "../store/reader";
import * as api from "../api/client";

const MAX_RECORD_S = 15;
const MIN_RECOMMENDED_S = 5;

/** File-or-record uploader for a reference-clip engine's voice list
 * (Chatterbox/TADA — rendered only when the engine's `voice_kind ===
 * "reference"`). Records via `MediaRecorder`/`getUserMedia`, capped at
 * `MAX_RECORD_S`, or accepts a picked file; either way `POST`s to
 * `/api/engines/{id}/voices` and relies on the `engine.status` SSE event
 * the API publishes afterward (see `applyEngineStatus`) to refresh the
 * voice list — this component just re-triggers `loadEngines()` too, as a
 * fallback in case that event is slow to arrive. */
export function VoiceUpload({ engineId }: { engineId: string }) {
  const loadEngines = useReaderStore((s) => s.loadEngines);

  const [name, setName] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [recordedBlob, setRecordedBlob] = useState<Blob | null>(null);
  const [recordedS, setRecordedS] = useState(0);
  const [recording, setRecording] = useState(false);
  const [elapsedS, setElapsedS] = useState(0);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const timerRef = useRef<number | null>(null);
  const streamRef = useRef<MediaStream | null>(null);

  function stopTimer(): void {
    if (timerRef.current != null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
  }

  /** Idempotent — safe to call even if the tracks were already stopped
   * (e.g. by `recorder.onstop`) or there's no active stream. */
  function stopStreamTracks(): void {
    streamRef.current?.getTracks().forEach((t) => t.stop());
    streamRef.current = null;
  }

  function stopRecording(): void {
    stopTimer();
    mediaRecorderRef.current?.stop();
    // `recorder.onstop` also stops the stream's tracks, but that only
    // fires once the recorder actually finishes stopping — stop them here
    // too so the mic is released immediately regardless of that timing.
    stopStreamTracks();
    setRecording(false);
  }

  // Unmount cleanup: without this, navigating away (or closing the picker)
  // mid-recording leaves the timer ticking, the MediaRecorder running, and
  // — worst of all — the mic's `getUserMedia` stream open (the browser's
  // recording indicator stays on) with nothing left to ever stop them.
  useEffect(() => {
    return () => {
      stopTimer();
      if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
        try {
          mediaRecorderRef.current.stop();
        } catch {
          // already stopped/inactive — fine
        }
      }
      stopStreamTracks();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function startRecording(): Promise<void> {
    setError(null);
    setFile(null);
    if (!navigator.mediaDevices?.getUserMedia) {
      setError("this browser doesn't support microphone recording");
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      chunksRef.current = [];
      const recorder = new MediaRecorder(stream);
      mediaRecorderRef.current = recorder;
      recorder.ondataavailable = (e) => {
        if (e.data.size > 0) chunksRef.current.push(e.data);
      };
      recorder.onstop = () => {
        const blob = new Blob(chunksRef.current, { type: recorder.mimeType || "audio/webm" });
        setRecordedBlob(blob);
        stopStreamTracks();
      };
      recorder.start();
      setRecording(true);
      setRecordedBlob(null);
      setElapsedS(0);
      const startedAt = Date.now();
      timerRef.current = window.setInterval(() => {
        const s = (Date.now() - startedAt) / 1000;
        setElapsedS(s);
        setRecordedS(s);
        if (s >= MAX_RECORD_S) stopRecording();
      }, 100);
    } catch (err) {
      setError(`microphone access failed: ${String(err)}`);
    }
  }

  function onFileChange(e: React.ChangeEvent<HTMLInputElement>): void {
    const f = e.target.files?.[0] ?? null;
    setFile(f);
    setRecordedBlob(null);
  }

  async function submit(): Promise<void> {
    const clip = recordedBlob ?? file;
    if (!clip) {
      setError("choose a file or record a clip first");
      return;
    }
    if (!name.trim()) {
      setError("give the voice a name");
      return;
    }
    setUploading(true);
    setError(null);
    try {
      await api.uploadVoice(engineId, clip, name.trim());
      setName("");
      setFile(null);
      setRecordedBlob(null);
      setRecordedS(0);
      setElapsedS(0);
      await loadEngines();
    } catch (err) {
      setError(String(err));
    } finally {
      setUploading(false);
    }
  }

  const hasClip = !!(recordedBlob || file);

  return (
    <div className="voice-upload">
      <div className="voice-upload-title">Add a voice (5-15s clip)</div>
      <div className="voice-upload-controls">
        <input
          type="text"
          className="voice-upload-name"
          placeholder="Voice name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          disabled={uploading}
        />
        <input
          type="file"
          accept="audio/*,.wav,.mp3,.m4a,.ogg,.webm"
          onChange={onFileChange}
          disabled={uploading || recording}
        />
        {!recording ? (
          <button type="button" onClick={() => void startRecording()} disabled={uploading}>
            ⏺ Record
          </button>
        ) : (
          <button type="button" onClick={stopRecording} className="voice-upload-recording">
            ⏹ Stop ({elapsedS.toFixed(1)}s / {MAX_RECORD_S}s)
          </button>
        )}
        <button
          type="button"
          className="voice-upload-submit"
          disabled={!hasClip || uploading || recording}
          onClick={() => void submit()}
        >
          {uploading ? "Uploading…" : "Upload"}
        </button>
      </div>

      {hasClip && !recording && (
        <div className="voice-upload-clip">
          {recordedBlob
            ? `Clip recorded (${recordedS.toFixed(1)}s)`
            : `Clip selected (${file?.name})`}
          {recordedBlob && recordedS < MIN_RECOMMENDED_S && (
            <span className="voice-upload-hint"> — a bit short; 5-15s works best</span>
          )}
        </div>
      )}
      {error && <div className="voice-upload-error">{error}</div>}
    </div>
  );
}
