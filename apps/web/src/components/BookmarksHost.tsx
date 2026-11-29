/** Keeps the open book's bookmarks loaded and live, and hosts the note
 * dialog. Mounted once by the reader. */

import { useEffect, useState } from "react";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import type { BookmarksChangedEvent } from "../api/types";
import { useEscapeToClose } from "../lib/useEscapeToClose";
import { useBookmarksStore } from "../store/bookmarks";
import { useReaderStore } from "../store/reader";
import { sentenceText } from "../lib/bookmarks";
import { IconClose } from "./modalIcons";

export function BookmarksHost() {
  const docId = useReaderStore((s) => s.currentDoc?.id ?? null);
  const editor = useBookmarksStore((s) => s.editor);

  useEffect(() => {
    void useBookmarksStore.getState().load(docId);
    if (!docId) return;
    const sub = subscribeToEvents(globalEventsUrl(), {
      "bookmarks.changed": (e: BookmarksChangedEvent) => {
        if (e.doc_id === docId) void useBookmarksStore.getState().load(docId);
      },
    });
    return () => sub.close();
  }, [docId]);

  return editor ? <NoteDialog /> : null;
}

function NoteDialog() {
  const editor = useBookmarksStore((s) => s.editor)!;
  const items = useBookmarksStore((s) => s.items);
  const docId = useBookmarksStore((s) => s.docId);
  const text = useReaderStore((s) => s.text);
  const close = useBookmarksStore((s) => s.closeEditor);
  const existing = editor.mode === "edit" ? items.find((b) => b.id === editor.id) : undefined;
  const quote = editor.mode === "new" ? editor.quote : (existing?.quote ?? (text && existing ? sentenceText(text, existing.sentence_id) : ""));
  const [note, setNote] = useState(existing?.note ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEscapeToClose(close);

  // The bookmark vanished (deleted on the phone) while the dialog was open.
  useEffect(() => {
    if (editor.mode === "edit" && !existing) close();
  }, [editor, existing, close]);

  async function save() {
    setBusy(true);
    setError(null);
    try {
      const st = useBookmarksStore.getState();
      if (editor.mode === "new" && docId) {
        await st.add(docId, { sentence_id: editor.sentenceId, end_sentence_id: editor.endSentenceId, note: note.trim() || null });
        const made = useBookmarksStore.getState().items.find(
          (b) => b.sentence_id === editor.sentenceId && (b.end_sentence_id ?? null) === (editor.endSentenceId ?? null),
        );
        // Re-bookmarking an existing spot: the note goes onto that bookmark.
        if (made && note.trim() && (made.note ?? "") !== note.trim()) await st.saveNote(made.id, note);
      } else if (existing) {
        await st.saveNote(existing.id, note);
      }
      close();
    } catch (err) {
      setError(String(err instanceof Error ? err.message : err));
      setBusy(false);
    }
  }

  return (
    <div className="modal-overlay" onClick={close}>
      <div className="modal bookmark-dialog" role="dialog" aria-label="Bookmark note" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2>{editor.mode === "new" ? "Bookmark with note" : "Bookmark note"}</h2>
          <button type="button" className="modal-close" aria-label="Close" onClick={close}>
            <IconClose />
          </button>
        </div>
        <div className="bookmark-dialog-body">
          {quote && <blockquote className="bookmark-quote">{quote}</blockquote>}
          <textarea
            className="bookmark-note-input"
            aria-label="Note"
            placeholder="Add a note (optional)"
            rows={4}
            autoFocus
            value={note}
            onChange={(e) => setNote(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) void save();
            }}
          />
          {error && <p className="bookmark-error" role="alert">{error}</p>}
          <div className="bookmark-dialog-actions">
            {editor.mode === "edit" && existing && (
              <button
                type="button"
                className="bookmark-delete"
                disabled={busy}
                onClick={() => void useBookmarksStore.getState().remove(existing.id).then(close).catch((e) => setError(String(e)))}
              >
                Delete
              </button>
            )}
            <span className="bookmark-dialog-spacer" />
            <button type="button" className="bookmark-cancel" onClick={close}>
              Cancel
            </button>
            <button type="button" className="settings-save" disabled={busy} onClick={() => void save()}>
              Save
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
