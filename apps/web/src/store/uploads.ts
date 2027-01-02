import { create } from "zustand";
import type { Document } from "../api/types";
import { addToCollection } from "../api/client";
import { useCollectionsStore } from "./collections";
import { isAudioFile, isLockedAudio, lockedProblem } from "../lib/recording";
import { useReaderStore } from "./reader";

/** The message shown for an upload that failed. `uploadAndTrack` throws
 * `ApiError` (see `api/client.ts`) for a server-rejected upload -- its
 * `.message` is the API's `detail` string (e.g. "not a valid EPUB"), not
 * `Error`'s default `String(err)` rendering ("ApiError: not a valid
 * EPUB"). Falls back to `String(err)` for anything that isn't an `Error`
 * (there shouldn't be any, but this must never itself throw). */
export function uploadErrorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

export const EXTENSIONS = [".pdf", ".epub", ".mobi", ".docx", ".txt", ".md", ".markdown"];
/** For a file without a known extension. The other formats go by name only:
 * browsers don't agree on their type, or use text/plain for any text. */
export const MIME_TYPES = ["application/pdf", "application/epub+zip"];

/** Why `file` can't be read in, or null when it can be tried. */
export function fileProblem(file: File): string | null {
  const name = file.name.toLowerCase();
  if (name.endsWith(".doc")) return "Old Word documents (.doc) can't be read. Save it as .docx first.";
  if (isLockedAudio(file)) return lockedProblem(file);
  if (isAudioFile(file)) return "This is an audiobook: add it with Add book… in All books.";
  if (!EXTENSIONS.some((e) => name.endsWith(e)) && !MIME_TYPES.includes(file.type)) {
    return "Only PDF, EPUB, MOBI, Word (.docx), text and Markdown files are supported.";
  }
  if (file.size === 0) return "This file is empty.";
  return null;
}

export interface UploadFailure {
  name: string;
  reason: string;
}

/** What one run of the queue (from the first file added to the queue being
 * empty again) read in. */
export interface UploadRun {
  added: Document[];
  failed: UploadFailure[];
}

/** One sentence per outcome: "Added 48 books. 2 couldn't be read: …". A
 * single file that failed gets only its reason, as before (#219). */
export function runSummary(run: UploadRun): string | null {
  const { added, failed } = run;
  if (added.length + failed.length === 0) return null;
  if (added.length === 0 && failed.length === 1) return failed[0].reason;
  const parts: string[] = [];
  if (added.length > 0) parts.push(`Added ${added.length === 1 ? "1 book" : `${added.length} books`}.`);
  if (failed.length > 0) {
    const list = failed.map((f) => `${f.name} (${f.reason.replace(/\.$/, "")})`).join("; ");
    parts.push(`${failed.length === 1 ? "1 file" : `${failed.length} files`} couldn't be read: ${list}.`);
  }
  return parts.join(" ");
}

interface UploadsState {
  /** Files read in so far in this run, and how many it has in all. */
  done: number;
  total: number;
  running: boolean;
  /** The current run, or the last one once it has finished. */
  run: UploadRun;
  /** Reads `files` in, one after another after any already waiting: a drop
   * of 50 books doesn't start 50 uploads and extractions at once (#219).
   * Resolves with what became of these files. */
  addFiles: (files: File[]) => Promise<UploadRun>;
  clear: () => void;
}

const EMPTY_RUN: UploadRun = { added: [], failed: [] };
let tail: Promise<unknown> = Promise.resolve();

export const useUploadsStore = create<UploadsState>((set, get) => ({
  done: 0,
  total: 0,
  running: false,
  run: EMPTY_RUN,

  addFiles: (files: File[]) => {
    if (files.length === 0) return Promise.resolve({ added: [], failed: [] });
    if (!get().running) set({ done: 0, total: 0, run: { added: [], failed: [] } });
    set((s) => ({ running: true, total: s.total + files.length }));
    const mine: UploadRun = { added: [], failed: [] };
    const work = tail.then(async () => {
      for (const file of files) {
        const problem = fileProblem(file);
        let outcome: { doc: Document } | UploadFailure;
        if (problem) {
          outcome = { name: file.name, reason: problem };
        } else {
          try {
            outcome = { doc: await useReaderStore.getState().uploadAndTrack(file) };
          } catch (err) {
            outcome = { name: file.name, reason: uploadErrorMessage(err) };
          }
        }
        if ("doc" in outcome) mine.added.push(outcome.doc);
        else mine.failed.push(outcome);
        set((s) => ({
          done: s.done + 1,
          run: "doc" in outcome
            ? { ...s.run, added: [...s.run.added, outcome.doc] }
            : { ...s.run, failed: [...s.run.failed, outcome] },
        }));
      }
      if (get().done >= get().total) set({ running: false });
      return mine;
    });
    tail = work;
    return work;
  },

  clear: () => {
    if (!get().running) set({ done: 0, total: 0, run: EMPTY_RUN });
  },
}));

/** Adds files from the library: into `collectionId` when there is one. The
 * library stays open; the new books are in it. */
export async function addBooks(files: File[], collectionId: string | null = null): Promise<void> {
  const run = await useUploadsStore.getState().addFiles(files);
  if (collectionId && run.added.length > 0) {
    await Promise.all(run.added.map((d) => addToCollection(collectionId, d.id).catch(() => {})));
    await Promise.all([useCollectionsStore.getState().load(), useReaderStore.getState().loadLibrary()]);
  }
}

/** Adds the files of the Uploads page, and opens the book when it was a
 * single one that was read in, as a single upload always did. */
export async function addAndOpen(files: File[], open: (docId: string) => void): Promise<void> {
  const run = await useUploadsStore.getState().addFiles(files);
  if (files.length === 1 && run.added.length === 1) open(run.added[0].id);
}
