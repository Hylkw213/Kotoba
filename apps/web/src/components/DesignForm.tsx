import { useEffect, useRef, useState } from "react";
import * as api from "../api/client";
import type { DesignTake } from "../api/types";
import { useAsyncAction } from "../lib/useAsyncAction";
import { IconPlay, IconStop } from "./modalIcons";
import { Button, IconButton, Select, TextArea, TextInput } from "../ui";

/** Enough to choose from; the engine keeps the last 12. */
const MAX_TAKES = 8;

/** The voice panel's footer while describing a voice: say what it sounds
 * like, listen to as many takes as you like (each one is a different voice),
 * and save the one you want. A new take plays as soon as it is there. */
export function DesignForm({
  engineId,
  languages,
  initialLanguage,
  playing,
  onTogglePlay,
  onCancel,
  onSave,
}: {
  engineId: string;
  languages: { code: string; label: string }[];
  initialLanguage: string;
  /** The preview key being played (see `takeKey`). */
  playing: string | null;
  onTogglePlay: (key: string, url: string) => void;
  onCancel: () => void;
  /** Saves and uses the take; resolves false when that failed. */
  onSave: (takeId: string, name: string) => Promise<boolean>;
}) {
  const [description, setDescription] = useState("");
  const [language, setLanguage] = useState(initialLanguage);
  const [takes, setTakes] = useState<{ n: number; take: DesignTake }[]>([]);
  const [chosen, setChosen] = useState<string | null>(null);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState<"take" | "save" | null>(null);
  const { run, error } = useAsyncAction();

  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);

  const ready = description.trim().length >= 3;

  async function makeTake(): Promise<void> {
    setBusy("take");
    await run(async () => {
      const take = await api.makeDesignTake(engineId, description.trim(), language);
      if (!mounted.current) return; // closed meanwhile: don't start talking
      setTakes((old) => [...old, { n: (old[old.length - 1]?.n ?? 0) + 1, take }].slice(-MAX_TAKES));
      setChosen(take.take_id);
      onTogglePlay(takeKey(take), takeUrl(take));
    });
    if (mounted.current) setBusy(null);
  }

  async function save(): Promise<void> {
    if (!chosen || !name.trim()) return;
    setBusy("save");
    await onSave(chosen, name.trim());
    if (mounted.current) setBusy(null);
  }

  return (
    <form
      className="blend-form design-form"
      aria-label="Describe a voice"
      onSubmit={(e) => {
        e.preventDefault();
        if (busy) return;
        if (chosen) void save();
        else if (ready) void makeTake();
      }}
    >
      {error && <div className="settings-error" role="alert">{error}</div>}
      <TextArea
        className="design-form-description"
        aria-label="What the voice sounds like"
        placeholder="An older man, gravelly and slow, slightly amused"
        rows={2}
        maxLength={300}
        autoFocus
        value={description}
        onChange={(e) => setDescription(e.target.value)}
      />
      <div className="design-form-row">
        <Select
          className="blend-form-name"
          aria-label="Language the voice reads"
          value={language}
          onChange={(e) => setLanguage(e.target.value)}
        >
          {languages.map((l) => (
            <option key={l.code} value={l.code}>{l.label}</option>
          ))}
        </Select>
        <Button
          className="voice-picker-manage"
          disabled={!ready || busy !== null}
          onClick={() => void makeTake()}
        >
          {takes.length === 0 ? "Try it" : "Try again"}
        </Button>
      </div>
      <p className="blend-form-hint" role="status">
        {busy === "take"
          ? "Making a voice\u2026 This takes a little while, longer if the model still has to load."
          : takes.length === 0
            ? "Say who is speaking and how: age, tone, pace, mood."
            : "Every try is a different voice. Pick the one you like."}
      </p>
      {takes.length > 0 && (
        <div className="design-form-takes" role="radiogroup" aria-label="Tries">
          {takes.map(({ n, take }) => (
            <div className="design-form-take" key={take.take_id}>
              <IconButton
                round
                className="voice-row-preview"
                label={playing === takeKey(take) ? `Stop try ${n}` : `Play try ${n}`}
                onClick={() => onTogglePlay(takeKey(take), takeUrl(take))}
              >
                {playing === takeKey(take) ? <IconStop /> : <IconPlay />}
              </IconButton>
              <label>
                <input
                  type="radio"
                  name="design-take"
                  checked={chosen === take.take_id}
                  onChange={() => setChosen(take.take_id)}
                />
                Try {n}
              </label>
            </div>
          ))}
        </div>
      )}
      {chosen && (
        <TextInput
          className="blend-form-name"
          placeholder="Name this voice"
          aria-label="Voice name"
          required
          maxLength={60}
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
      )}
      <div className="voice-picker-confirm-actions">
        <Button className="voice-picker-manage" onClick={onCancel}>
          Cancel
        </Button>
        <Button variant="primary" type="submit" className="settings-save" disabled={!chosen || !name.trim() || busy !== null}>
          {busy === "save" ? "Saving\u2026" : "Save and use"}
        </Button>
      </div>
    </form>
  );
}

function takeKey(take: DesignTake): string {
  return `take:${take.take_id}`;
}

function takeUrl(take: DesignTake): string {
  return `data:audio/wav;base64,${take.audio_wav_b64}`;
}
