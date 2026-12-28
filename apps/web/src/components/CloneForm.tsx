import { useState } from "react";
import { ListenButton, type Listen } from "./ListenButton";
import { Button, ButtonRow, FilePicker, Select, TextInput } from "../ui";

/** The voice panel's footer while cloning a voice: a recording, the language
 * to read in and a name. */
export function CloneForm({
  languages,
  initialLanguage,
  listen,
  onTry,
  onCancel,
  onSave,
}: {
  languages: { code: string; label: string }[];
  initialLanguage: string;
  listen: Listen;
  /** A sample of the cloned voice. */
  onTry: (file: File, language: string) => Promise<string>;
  onCancel: () => void;
  /** Saves and uses the voice; the panel shows what went wrong. */
  onSave: (file: File, name: string, language: string) => Promise<boolean>;
}) {
  const [file, setFile] = useState<File | null>(null);
  const [language, setLanguage] = useState(initialLanguage);
  const [name, setName] = useState("");
  const [busy, setBusy] = useState(false);
  const ready = file !== null && name.trim() !== "" && !busy;

  return (
    <form
      className="blend-form"
      aria-label="Clone a voice"
      onSubmit={(e) => {
        e.preventDefault();
        if (!ready) return;
        setBusy(true);
        void onSave(file, name.trim(), language).then((ok) => !ok && setBusy(false));
      }}
    >
      <p className="blend-form-hint">
        Choose a recording of one person speaking clearly, without music. 10 to 20 seconds is best. Only use a voice
        you have permission to copy.
      </p>
      <FilePicker
        size="sm"
        className="design-form-file"
        aria-label="Recording"
        accept="audio/*,video/*"
        onChange={(e) => setFile(e.target.files?.[0] ?? null)}
      >
        {file ? file.name : "Choose a recording…"}
      </FilePicker>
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
          recipe={file ? JSON.stringify([file.name, file.size, file.lastModified, language]) : ""}
          make={() => onTry(file!, language)}
          disabled={!file || busy}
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
