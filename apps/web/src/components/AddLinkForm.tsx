import { useState, type FormEvent } from "react";
import { uploadErrorMessage } from "./Upload";

/** One line to paste a link in, with its button and error. Used for an
 * article (Uploads) and for a feed (Feeds), #140. `onAdd` does the work and
 * throws to show an error; the field is emptied when it succeeds. */
export function AddLinkForm({
  label,
  placeholder,
  button,
  busyText,
  onAdd,
}: {
  label: string;
  placeholder: string;
  button: string;
  busyText: string;
  onAdd: (url: string) => Promise<void>;
}) {
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const link = url.trim();
    if (!link || busy) return;
    setBusy(true);
    setError(null);
    try {
      await onAdd(link);
      setUrl("");
    } catch (err) {
      setError(uploadErrorMessage(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="add-link" onSubmit={(e) => void submit(e)}>
      <div className="add-link-row">
        <input
          type="text"
          inputMode="url"
          autoComplete="off"
          spellCheck={false}
          aria-label={label}
          placeholder={placeholder}
          value={url}
          disabled={busy}
          onChange={(e) => {
            setUrl(e.target.value);
            setError(null);
          }}
        />
        <button type="submit" disabled={busy || !url.trim()}>
          {busy ? busyText : button}
        </button>
      </div>
      {error && (
        <p className="add-link-error" role="alert">
          {error}
        </p>
      )}
    </form>
  );
}
