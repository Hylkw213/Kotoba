/** The recordings: audiobooks read by a person, as the voice of a book. By
 * book; kept up to date by `recording.changed` (`App.tsx`). */

import { create } from "zustand";
import * as api from "../api/client";
import type { Document, Engine, Recording, RecordingChangedEvent } from "../api/types";
import { formatDuration } from "../lib/format";
import { RECORDING } from "../lib/recording";
import { useReaderStore } from "./reader";

interface RecordingsState {
  byDoc: Record<string, Recording>;
  load: () => Promise<void>;
  onChanged: (evt: RecordingChangedEvent) => Promise<void>;
  /** The event connection was lost for a while: what it would have told. */
  eventsBack: () => Promise<void>;
  /** As the voice of `docId`, or (null) as a book of its own. */
  add: (files: File[], docId: string | null, signal?: AbortSignal) => Promise<Document>;
  remove: (docId: string) => Promise<void>;
  retry: (docId: string) => Promise<void>;
  /** To another book, or (null) to one of its own. Answers that book. */
  move: (docId: string, to: string | null) => Promise<Document>;
}

export const useRecordingsStore = create<RecordingsState>((set, get) => {
  const put = (docId: string, recording: Recording | null) =>
    set((s) => {
      const byDoc = { ...s.byDoc };
      if (recording) byDoc[docId] = recording;
      else delete byDoc[docId];
      return { byDoc };
    });
  const putBook = (doc: Document) =>
    useReaderStore.setState((s) => ({ documents: [doc, ...s.documents.filter((d) => d.id !== doc.id)] }));
  return {
    byDoc: {},
    load: async () => {
      const all = await api.listRecordings();
      set({ byDoc: Object.fromEntries(all.map((r) => [r.document_id, r])) });
    },
    onChanged: async (evt) => {
      const before = get().byDoc[evt.doc_id];
      put(evt.doc_id, evt.recording);
      if (evt.recording?.stated_s != null && before?.stated_s == null) useReaderStore.getState().setNotice(breaksOff(evt.recording));
      if (evt.voice_changed) await useReaderStore.getState().refreshVoice(evt.doc_id);
      if (evt.parts_changed) await useReaderStore.getState().refreshParts(evt.doc_id);
    },
    eventsBack: async () => {
      const reader = useReaderStore.getState();
      const open = reader.currentDocId;
      const before = reader.currentDoc?.engine_id;
      await Promise.all([get().load(), open && reader.currentDoc ? reader.refreshVoice(open) : null]);
      if (!open || ![before, useReaderStore.getState().currentDoc?.engine_id].includes(RECORDING)) return;
      // Text that is made from the audio can have grown meanwhile.
      if (get().byDoc[open]?.own_text) await reader.completeText(open);
      else await reader.refreshParts(open);
    },
    add: async (files, docId, signal) => {
      const doc = await api.addRecording(files, docId, signal);
      putBook(doc);
      await get().load();
      return doc;
    },
    remove: async (docId) => {
      await api.removeRecording(docId);
      put(docId, null);
    },
    retry: async (docId) => put(docId, await api.retryRecording(docId)),
    move: async (docId, to) => {
      const doc = await api.moveRecording(docId, to);
      put(docId, null);
      putBook(doc);
      return doc;
    },
  };
});

export function useRecording(docId: string | null | undefined): Recording | null {
  return useRecordingsStore((s) => (docId ? (s.byDoc[docId] ?? null) : null));
}

/** A file of it holds much less sound than it says. */
export function breaksOff(recording: Recording): string {
  return `Only ${formatDuration(recording.duration_s)} of about ${formatDuration(recording.stated_s ?? 0)} of this audiobook could be read. One of its files may be cut off or damaged.`;
}

/** What the voice of a recording is called. */
export function narratorName(recording: Pick<Recording, "narrator"> | null | undefined): string {
  return recording?.narrator || "Human narrator";
}

/** The names of a voice and of what makes it; the voice is null when it isn't
 * known (deleted). */
export function voiceNames(
  ref: { engine_id?: string | null; voice_id?: string | null },
  engines: Engine[],
): { engine: string | null; voice: string | null } {
  if (ref.engine_id === RECORDING) {
    const own = Object.values(useRecordingsStore.getState().byDoc).find((r) => r.voice_id === ref.voice_id);
    return { engine: "Audiobook", voice: narratorName(own) };
  }
  const engine = engines.find((e) => e.id === ref.engine_id);
  return {
    engine: engine?.display_name ?? ref.engine_id ?? null,
    voice: engine?.voices.find((v) => v.id === ref.voice_id)?.name ?? null,
  };
}
