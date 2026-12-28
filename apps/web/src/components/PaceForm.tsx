import { useState } from "react";
import type { Pace } from "../api/types";
import { ListenButton, type Listen } from "./ListenButton";
import type { Voice } from "../lib/voiceSamples";
import { Button, ButtonRow, Select, TextInput } from "../ui";

const PACES: [Pace, string][] = [
  ["very-slow", "Very slow"],
  ["slow", "Slow"],
  ["calm", "Calm"],
  ["brisk", "Brisk"],
  ["fast", "Fast"],
];

/** The voice panel's footer while changing a voice's pace: which voice, how
 * fast it speaks and a name. Unlike the playback speed, the voice itself
 * speaks slower or faster, with the pauses that go with it. */
export function PaceForm({
  voices,
  initialVoice,
  listen,
  onTry,
  onCancel,
  onSave,
}: {
  voices: Voice[];
  initialVoice: string;
  listen: Listen;
  /** A sample of the voice at that pace. */
  onTry: (voiceId: string, pace: Pace) => Promise<string>;
  onCancel: () => void;
  /** Saves and uses the voice; the panel shows what went wrong. */
  onSave: (voiceId: string, pace: Pace, name: string) => Promise<boolean>;
}) {
  const [voice, setVoice] = useState(initialVoice);
  const [pace, setPace] = useState<Pace>("slow");
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const ready = name.trim() !== "" && !busy;

  return (
    <form
      className="blend-form"
      aria-label="Change the pace"
      onSubmit={(e) => {
        e.preventDefault();
        if (!ready) return;
        setBusy(true);
        void onSave(voice, pace, name.trim()).then((ok) => !ok && setBusy(false));
      }}
    >
      <p className="blend-form-hint">The voice itself speaks slower or faster, apart from the playback speed.</p>
      <div className="design-form-row">
        <Select
          className="blend-form-name"
          aria-label="Voice"
          value={voice}
          onChange={(e) => setVoice(e.target.value)}
        >
          {voices.map((v) => (
            <option key={v.id} value={v.id}>
              {v.name} ({v.language_label})
            </option>
          ))}
        </Select>
        <Select
          className="blend-form-name"
          aria-label="Pace"
          value={pace}
          onChange={(e) => setPace(e.target.value as Pace)}
        >
          {PACES.map(([value, label]) => (
            <option key={value} value={value}>{label}</option>
          ))}
        </Select>
      </div>
      <TextInput
        className="blend-form-name"
        placeholder="Name this voice"
        aria-label="Voice name"
        required
        maxLength={60}
        value={name}
        onChange={(e) => setName(e.target.value)}
      />
      <ButtonRow
        align="end"
        start={
          <ListenButton
          listen={listen}
          recipe={JSON.stringify([voice, pace])}
          make={() => onTry(voice, pace)}
          disabled={busy}
        />
        }
      >
        <Button className="voice-picker-manage" onClick={onCancel}>
          Cancel
        </Button>
        <Button variant="primary" type="submit" className="settings-save" disabled={!ready}>
          {busy ? "Saving\u2026" : "Save and use"}
        </Button>
      </ButtonRow>
    </form>
  );
}
