/** Reader state: library, current doc, its text/chunks, settings/position,
 * and extraction progress. SSE wiring lives in components (see
 * `components/Upload.tsx`/`Reader.tsx`); the store just exposes plain
 * actions those subscriptions call into, which keeps the store trivially
 * testable without a real EventSource.
 */

import { chunksInUnits } from "../lib/codePoints";
import { DAMAGED_TEXT } from "../lib/damagedText";
import { isReadable } from "../lib/readable";
import { RECORDING } from "../lib/recording";
import { create } from "zustand";
import { loadStoredFocusMode, storeFocusMode } from "../lib/focusMode";
import { loadStoredSidebarCollapsed, storeSidebarCollapsed } from "../lib/sidebarCollapsed";
import * as api from "../api/client";
import { useAudioStore } from "./audio";
import { docEventsUrl, subscribeToEvents } from "../api/sse";
import type {
  Chunk,
  ChunkAudioStatus,
  AudioMode,
  Document,
  DocumentDetailsUpdate,
  DocumentSettingsUpdate,
  DocumentText,
  DocLearningEvent,
  DocPositionEvent,
  Engine,
  EngineStatusEvent,
  ExtractDoneEvent,
  ExtractFailedEvent,
  ExtractProgressEvent,
  GenerationState,
  PositionUpdate,
  Settings,
  SettingsUpdate,
  SynthesisProgress,
} from "../api/types";
export interface ExtractionProgress {
  stage: string;
  pct: number | null;
}

/** The chapter a saved `position_sentence_id` belongs to (via the sentence's
 * block), or `null` if there's no saved position or it doesn't resolve to
 * any block (stale/foreign id). */
export function chapterIdForSentence(text: DocumentText, sentenceId: string | null): string | null {
  if (!sentenceId) return null;
  const block = text.blocks.find((b) => b.sentences.some((s) => s.id === sentenceId));
  return block?.chapter_id ?? null;
}

/** What `refreshSynthesisProgress` found and the store doesn't have yet: the
 * library asks for every book, and drawing all of them again after each
 * answer froze it for a minute with 1500. */
let foundProgress: ReaderState["synthesisProgress"] = {};
let progressTimer: ReturnType<typeof setTimeout> | undefined;

/** The same for how far reading the books in is: a dozen events per book, which
 * with a folder of 300 froze the library for half a minute. */
const foundStages = new Map<string, Pick<Document, "extract_stage" | "extract_pct">>();
let stageTimer: ReturnType<typeof setTimeout> | undefined;

/** Books that went to the Trash, here or on another device: the player still saves the position
 * of one it had loaded, and the api no longer knows it. */
const trashedIds = new Set<string>();

/** Books THIS client is deleting: their `doc.deleted` echo (which can come
 * before the DELETE's own answer) is not "moved on another device". */
const ownDeletes = new Set<string>();
const OWN_DELETE_MEMORY_MS = 30_000;

/** Whether `doc.deleted` for `id` is the echo of this client's own delete. */
export function isOwnDelete(id: string): boolean {
  return ownDeletes.has(id);
}

/** What the window says when the open or playing book was trashed elsewhere. */
export function goneElsewhereMessage(title: string | null | undefined): string {
  return title
    ? `“${title}” was moved to the Trash on another device.`
    : "This book was moved to the Trash on another device.";
}

/** The open-error text for a book the api no longer has (404). */
export const BOOK_GONE_MESSAGE =
  "This book isn't in the library any more. It may have been moved to the Trash on another device.";

/** Positions THIS client wrote whose echo is still to come. The api
 * broadcasts `doc.position` for every save including ours, and our own echo
 * must never move the playhead. Several, as quick saves (reading on without
 * the voice) overtake the echo of the first; each counts once, as the phone
 * can come back to the same place later. */
let ownPositionWrites: { docId: string; sentenceId: string | null; offsetS: number; at: number; answered?: boolean; kept?: boolean }[] = [];
/** An echo that isn't here this long after the api's answer got lost with the
 * events connection. */
const OWN_ECHO_MS = 10_000;
/** Sent before the events connection came back and answered after it: the echo
 * comes with the answer, or was lost. */
const KEPT_ECHO_MS = 2_000;

/** The api's place for `docId` was just asked for: echoes still to come say
 * nothing newer, and those that got lost must not be waited for. */
export function forgetOwnPositionWrites(docId: string): void {
  ownPositionWrites = ownPositionWrites.filter((w) => w.docId !== docId);
}

/** The events connection is back after a drop: echoes sent meanwhile are lost,
 * also those of books that have closed since (no player asks for their place),
 * and the cards may have missed changes. A save without an answer can still
 * have its echo to come. */
export function eventsBack(): void {
  ownPositionWrites = ownPositionWrites.filter((w) => !w.answered);
  for (const w of ownPositionWrites) w.kept = true;
  heardPlaces.clear(); // what is asked for from now on is newer
  void useReaderStore.getState().loadLibrary();
}

/** Whether a `doc.position` event is no news: the echo of an own write, or
 * a place from before one (events come in the order the api saved them, so
 * while our echo is still to come, this one is older). Asked once per event. */
function takeOwnPositionWrite(docId: string, sentenceId: string | null, offsetS: number): boolean {
  const since = Date.now() - OWN_ECHO_MS;
  ownPositionWrites = ownPositionWrites.filter((w) => !w.answered || w.at >= since);
  const i = ownPositionWrites.findIndex(
    (w) => w.docId === docId && w.sentenceId === sentenceId && Math.abs(w.offsetS - offsetS) < 1e-6,
  );
  if (i >= 0) ownPositionWrites.splice(i, 1);
  return i >= 0 || ownPositionWrites.some((w) => w.docId === docId);
}

/** The last place heard of per book. An answer the api gave before it can
 * come in after it, and must not put the older place back. */
const heardPlaces = new Map<string, DocPositionEvent>();

const placeOf = ({ doc_id: _, ...place }: DocPositionEvent) => place;

export function withHeardPlace(doc: Document): Document {
  const heard = heardPlaces.get(doc.id);
  if (!heard?.last_active_at || Date.parse(heard.last_active_at) <= Date.parse(doc.last_active_at ?? "1970-01-01")) return doc;
  return { ...doc, ...placeOf(heard) };
}

/** Test hook: forget the own writes and the places heard of. */
export function resetOwnPositionWrite(): void {
  ownPositionWrites = [];
  heardPlaces.clear();
}

export interface ReaderState {
  documents: Document[];
  /** Soft-deleted documents (`deleted_at` set) -- the Trash tab's list,
   * fetched on demand by `loadTrash` (see `Trash.tsx`). Not kept in sync
   * automatically; `removeDocument`/`restoreDocument` both refresh it. */
  trash: Document[];
  trashLoading: boolean;
  currentDocId: string | null;
  currentDoc: Document | null;
  text: DocumentText | null;
  chunks: Chunk[];
  readiness: Record<string, ChunkAudioStatus>;
  /** The chapter the reader is in: the one on screen in the text view (it
   * scrolls through the whole book, see `TextView`), or the one opened. */
  currentChapterId: string | null;
  /** Bumped by `setCurrentChapter`: a request to GO to a chapter (chapter
   * list, chapter nav, a seek into another chapter), which `TextView`
   * scrolls to. `setVisibleChapter` (the text view reporting what is on
   * screen) leaves it alone. */
  chapterNavNonce: number;
  /** Reader focus mode: hide the library sidebar and the chapter list so
   * only the text column + player bar remain (`f` / the ⛶ button, Esc to
   * leave). A display preference persisted via `lib/focusMode.ts`. */
  focusMode: boolean;
  /** The app sidebar hidden on its own (`b` / the header's hide button),
   * leaving the reader's chapter list alone -- unlike `focusMode`. Only
   * honoured with a document open. Persisted via `lib/sidebarCollapsed.ts`. */
  sidebarCollapsed: boolean;
  /** Bumped by `requestRecenter` — a "scroll me back to what's being
   * read" signal for `TextView`, which owns the actual scrolling (and the
   * follow/pause state a manual scroll toggles). A monotonic counter
   * rather than a boolean flag so repeated presses each fire once and
   * nothing has to be reset afterwards. */
  recenterNonce: number;
  /** Whether the text view auto-scrolls to keep the spoken sentence in
   * view. A manual scroll turns it off; "Back to current" (or a sentence
   * click / recenter) turns it back on. No automatic resume. */
  followingPlayback: boolean;
  extraction: ExtractionProgress | null;
  engines: Engine[];
  libraryLoading: boolean;
  /** `documents` was asked for and answered (or failed) at least once: until
   * then an empty list says nothing. */
  libraryLoaded: boolean;
  /** The last `loadLibrary` failed: `documents` may be out of date, or empty. */
  libraryFailed: boolean;
  docLoading: boolean;
  /** Why opening `currentDocId` failed (timeout, server error); null otherwise.
   * Reader shows the "Couldn't open this book" panel while it's set. */
  openError: string | null;
  error: string | null;
  /** App-level defaults applied to newly uploaded documents (see
   * `SettingsDialog.tsx`) -- `null` until `loadSettings` resolves once,
   * same "not fetched yet" convention `text`/`chunks` use. */
  settings: Settings | null;
  /** Synthesis coverage per document, keyed by doc id -- fetched on demand
   * via `refreshSynthesisProgress` (Library/Reader poll it and refresh it
   * off `chunk.ready` SSE; see those components for the cadence). Absent
   * until the first fetch resolves for that doc, same "not fetched yet"
   * convention `text`/`chunks` use. */
  synthesisProgress: Record<string, SynthesisProgress>;
  /** The explicit generation queue (M11) -- `null` until the first
   * `refreshGeneration()` resolves, same "not fetched yet" convention as
   * `settings`/`text`. Kept fresh app-wide by `App.tsx`'s global SSE
   * subscription (`applyGenerationState`, below) regardless of whether
   * the Queue is even open -- see that action's docstring for
   * why the panel itself doesn't need its own subscription. */
  generation: GenerationState | null;

  /** A library folder was just chosen and is being read (`saveLibraryFolder`). */
  findingBooks: boolean;
  loadLibrary: () => Promise<void>;
  /** Fetches the Trash tab's list (see `Trash.tsx`). */
  loadTrash: () => Promise<void>;
  /** `once`: only to open it, not added (`Document.ephemeral`). */
  uploadAndTrack: (file: File, once?: boolean) => Promise<Document>;
  openDocument: (id: string) => Promise<void>;
  /** Open `id` unless it's already loaded or loading. Re-runs the open when
   * the previous attempt errored or has been loading longer than the timeout. */
  ensureOpen: (id: string) => Promise<void>;
  closeDocument: () => void;
  removeDocument: (id: string) => Promise<void>;
  /** Undoes a soft delete (`POST /api/docs/{id}/restore`) and refreshes
   * both `documents` and `trash` -- the restored doc can land back in
   * either the Documents or Library tab depending on `library_book_id`,
   * so the simplest correct thing is to just reload both lists. */
  restoreDocument: (id: string) => Promise<void>;
  /** Removes a book that is in the Trash for good. */
  deleteForever: (id: string) => Promise<void>;
  /** PATCH one document's settings by id (the library grid's per-card
   * "Generate" toggle) -- unlike `updateSettings` this doesn't require the
   * doc to be the open one. Keeps `currentDoc` in step if it is. */
  updateDocumentSettingsById: (id: string, update: DocumentSettingsUpdate) => Promise<void>;
  /** Puts an uploaded book in the library folder, in the background. */
  moveToLibrary: (id: string) => Promise<void>;
  /** Keeps a book that was only opened: in the library folder when there is one. */
  keepDocument: (id: string) => Promise<void>;
  reextractDocument: (id: string) => Promise<void>;
  updateDocumentDetails: (id: string, update: DocumentDetailsUpdate) => Promise<void>;
  /** Go to a chapter: the text view scrolls there. */
  setCurrentChapter: (chapterId: string) => void;
  /** The text view's report of the chapter on screen: no scrolling. */
  setVisibleChapter: (chapterId: string) => void;
  setFocusMode: (on: boolean) => void;
  setSidebarCollapsed: (on: boolean) => void;
  /** Ask `TextView` to scroll the sentence being read back into the
   * middle of the reader (the player bar's re-centre button). Callers that also
   * need the right chapter open go through `player.recenter()` instead
   * (`PlayerContext`), which switches chapters first. */
  requestRecenter: () => void;
  setFollowingPlayback: (on: boolean) => void;
  updateSettings: (update: DocumentSettingsUpdate) => Promise<void>;
  /** PUT the *currently open* document's position. Only safe where the
   * caller knows the position it measured belongs to whatever `currentDocId`
   * is right now — the player does NOT (see `updateDocumentPositionById`). */
  updatePosition: (update: PositionUpdate) => Promise<void>;
  /** PUT one document's position BY ID -- the form the player saves
   * through, and the only safe one from a `useEffect` cleanup or an
   * unmount. Resolves to what the api has now: a newer place, when this one
   * was sent too late.
   *
   * Those run *after* `openDocument` has already pointed `currentDocId`
   * at the next document, so a save routed through `currentDocId` wrote
   * the OLD document's sentence id onto the NEW one. Sentence ids are
   * per-document (`b814:s0` is a real, entirely unrelated sentence in most
   * books), so nothing rejected it: the incoming document's real reading
   * position was silently replaced by a random spot in its own text, and
   * `reading_progress` with it. Observed live on three books left holding
   * the same `b814:s0` at `offset 0`, one of which has no KOReader sidecar
   * and so could only have been written by the player. */
  updateDocumentPositionById: (
    id: string,
    update: PositionUpdate,
    opts?: { keepalive?: boolean },
  ) => Promise<Document | undefined>;

  /** `text`/`chunks` are only the start of a long book; the rest is still
   * being prepared and `completeText` adds it. */
  textPartial: boolean;
  /** Fetches the open book's text again if that was only its start and the
   * rest is there now. What was loaded is exactly how the full text begins,
   * so playback, the chapter and the highlight carry on undisturbed. */
  completeText: (docId: string) => Promise<void>;
  /** The book got another voice than it was given here (a recording). */
  refreshVoice: (docId: string) => Promise<void>;
  /** Which parts of the open book can be played, and which are left out. */
  refreshParts: (docId: string) => Promise<void>;
  onExtractProgress: (docId: string, stage: string, pct: number | null) => void;
  /** `extract.readable`: opens the book if it is the one being waited for. */
  onExtractReadable: (docId: string) => Promise<void>;
  onExtractDone: (docId: string) => Promise<void>;
  onExtractFailed: (docId: string, error: string | null) => void;
  /** The GLOBAL-topic counterpart of `onExtractProgress` -- patches
   * `extract_stage`/`extract_pct` straight onto the matching `documents`
   * row (`Document` already carries both, see `api/types.ts`) for EVERY
   * document, not just `currentDocId` (which `onExtractProgress`/
   * `extraction` are for -- Reader.tsx's own panel). Subscribed in
   * `App.tsx` alongside `engine.status`/`generation.queue`; harmless to
   * also fire for the open document (idempotent, same as the two
   * subscriptions `reextractDocument` already tolerates). */
  onLibraryExtractProgress: (docId: string, stage: string, pct: number | null) => void;
  /** The GLOBAL-topic counterpart of `onExtractDone`, for a document that
   * isn't (necessarily) the open one -- refetches the full `Document` so
   * the card picks up its real extracted title/page_count, same reasoning
   * as `onExtractDone`. */
  onLibraryExtractDone: (docId: string) => Promise<void>;
  /** The GLOBAL-topic counterpart of `onExtractFailed`. */
  onLibraryExtractFailed: (docId: string, error: string | null) => void;
  /** `cover.ready` -- the cover thumbnail lands on disk sometime AFTER
   * `extract.done` (cover extraction is its own step, past the point the
   * document's text/chunks are already ready), so the refetch triggered by
   * `onLibraryExtractDone`/`onExtractDone` reliably sees `has_cover: false`
   * and the library grid is stuck on the placeholder until a full page
   * reload. A one-field patch (no refetch -- everything else about the
   * document is already correct) fixes that the moment the real event
   * arrives. */
  onCoverReady: (docId: string) => void;
  /** `doc.preview` -- a new book's cover, title and author are known. Also adds
   * a book the list doesn't have yet: a folder is imported book by book, and
   * the list itself is only fetched at the end. */
  onDocPreview: (docId: string) => Promise<void>;
  /** `doc.learning` -- a book was made one to learn with, or a normal one
   * again, here or on the phone. */
  onDocLearning: (evt: DocLearningEvent) => void;
  /** `doc.position` -- another client (the phone) moved a document's
   * reading position. Patches that doc's list entry (the library card's
   * "N% read") and, if it is the open document, `currentDoc` (the player
   * bar's idle "resume" display), and publishes the event as
   * `lastDocPositionEvent`; `usePositionPersistence` re-primes the paused
   * engine from that (skipping this client's own echoes, see
   * `takeOwnPositionWrite`). */
  onDocPosition: (evt: DocPositionEvent) => void;
  /** `doc.deleted` -- a book went to the Trash, here or on another client
   * (the phone). Drops its card and, if it is the open document, closes it
   * and, unless this client deleted it, sets `notice`. Returns whether it
   * was the open document. Safe to call twice (own delete + its echo). The
   * player side (stopping playback) is `useDocRemovedSync`. */
  onDocDeleted: (docId: string) => boolean;
  /** `doc.restored` -- a book came back from the Trash: refetch the
   * library (the card comes back) and the Trash list. */
  onDocRestored: (docId: string) => Promise<void>;
  /** A one-off message for the window's toast (e.g. "moved to the Trash on
   * another device"); `null` once shown. */
  notice: string | null;
  setNotice: (notice: string | null) => void;
  /** The latest `doc.position` event that is news (`takeOwnPositionWrite`);
   * identity changes per event. */
  lastDocPositionEvent: DocPositionEvent | null;
  loadEngines: () => Promise<void>;
  applyEngineStatus: (evt: EngineStatusEvent) => void;

  /** GET /api/generation -- see `generation` above. Swallows errors like
   * `refreshSynthesisProgress` does (a missed poll tick just tries again). */
  refreshGeneration: () => Promise<void>;
  /** Merges a `generation.queue` SSE payload straight into the store. The
   * event's payload IS the full `GenerationState` (the same shape `GET
   * /api/generation`/every mutation endpoint returns -- see
   * `apps/api/app/routers/generation.py`), so, like `applyEngineStatus`
   * above, this is a plain replace rather than a fetch-and-merge. Subscribed
   * globally in `App.tsx` (always live, independent of whether
   * the Queue is open) -- the panel's own 3s poll exists only to
   * catch the numbers moving *within* the active item, which the backend
   * deliberately does not publish a per-chunk event for. */
  applyGenerationState: (state: GenerationState) => void;
  /** POST /api/generation/queue -- "Download audiobook" (`position`
   * omitted, appends) / "Generate next" (`position: 0`). Takes the returned
   * `GenerationState` straight into the store (no follow-up GET) and
   * patches the affected document's `background_synthesis` so its library
   * card / Reader button reflect "queued" immediately, without waiting on
   * a `loadLibrary()` round trip. `fromPosition`: prepare only from the
   * reading position on (true) or the whole book (false). */
  enqueueGeneration: (docId: string, position?: number | null, fromPosition?: boolean) => Promise<void>;
  /** POST /api/generation/queue/batch -- download several books at once
   * (`position` null/omitted appends, `0` puts them first). */
  enqueueGenerationBatch: (docIds: string[], position?: number | null) => Promise<void>;
  /** POST /api/generation/retry/{id} -- re-arm a book's failed parts. */
  retryGeneration: (docId: string) => Promise<void>;
  /** PUT /api/generation/paused -- "Pause all" / "Resume" downloads. */
  setDownloadsPaused: (paused: boolean) => Promise<void>;
  /** DELETE /api/generation/queue/{docId} -- "Stop generating" / "Remove
   * from queue" (the same call either way -- see `Library.tsx`'s menu).
   * Same store-patching as `enqueueGeneration`. */
  dequeueGeneration: (docId: string) => Promise<void>;
  /** POST /api/docs/{id}/audio-mode (ADR 0033): optimistic, reverts the
   * document's mode and rethrows if the call fails. */
  setAudioMode: (docId: string, mode: AudioMode) => Promise<void>;
  /** POST /api/generation/order -- the panel's ↑/↓ reorder controls. */
  reorderGeneration: (docIds: string[]) => Promise<void>;
  /** The Queue page's "Prepare now", for a queued book. */
  prepareGenerationNow: (docId: string) => Promise<void>;

  loadSettings: () => Promise<void>;
  /** Adds or removes a favourite voice (shown at once, undone if saving
   * fails). */
  toggleFavouriteVoice: (engineId: string, voiceId: string) => Promise<void>;
  saveSettings: (update: SettingsUpdate) => Promise<void>;

  /** Fetches synthesis coverage for `docId` (the doc's own current
   * engine/voice -- see `api.getSynthesisProgress`) and merges it into
   * `synthesisProgress`. Swallows errors (a transient poll failure just
   * means the next 10s interval / SSE-triggered refresh tries again) so
   * callers can fire this without their own try/catch. */
  refreshSynthesisProgress: (docId: string) => Promise<void>;
}

/** A load older than this is treated as stuck (matches the client's request timeout). */
const OPEN_TIMEOUT_MS = 30_000;
let openStartedAt = 0;
let trashLoads = 0;

function openErrorMessage(err: unknown): string {
  // Not the api's raw "document 'doc-…' not found".
  if (err instanceof api.ApiError && err.status === 404) return BOOK_GONE_MESSAGE;
  if (err instanceof Error && err.message) return err.message;
  return "Something went wrong while loading it.";
}

/** A user dequeue drops 'full' back to 'save' (mirrors the api, ADR 0033). */
function dequeued(d: Document): Document {
  return { ...d, background_synthesis: false, audio_mode: d.audio_mode === "full" ? "save" : d.audio_mode, prepared_at: d.audio_mode === "full" ? null : d.prepared_at, prepare_from_sentence_id: null };
}

/** What is chosen for a book or said about it, which can also be changed on
 * the phone or with the `kotoba` command. */
const CHOICES = [
  "title", "author", "series", "series_index", "language", "language_override", "detected_language",
  "engine_id", "voice_id", "speed", "finished", "learning",
  "skip_captions", "skip_footnotes", "skip_tables", "skip_front_matter", "skip_references",
] as const satisfies readonly (keyof Document)[];

/** The open book with what these fresh rows say was chosen for it, except what
 * changed in this window after they were asked for (`asked`: the open book
 * then). Its place is the player's. `Document.ephemeral` never goes back to true. */
function openWithChoices(open: Document | null, fresh: Document[], asked: Document | null): Document | null {
  const row = open && fresh.find((d) => d.id === open.id);
  if (!row) return open;
  const found: Partial<Document> = open.ephemeral && !row.ephemeral ? { ephemeral: false } : {};
  if (asked?.id === open.id) {
    for (const k of CHOICES) if (open[k] === asked[k] && row[k] !== open[k]) Object.assign(found, { [k]: row[k] });
  }
  return Object.keys(found).length > 0 ? { ...open, ...found } : open;
}

export const useReaderStore = create<ReaderState>((set, get) => ({
  documents: [],
  trash: [],
  trashLoading: false,
  currentDocId: null,
  currentDoc: null,
  text: null,
  chunks: [],
  readiness: {},
  currentChapterId: null,
  chapterNavNonce: 0,
  focusMode: loadStoredFocusMode(),
  sidebarCollapsed: loadStoredSidebarCollapsed(),
  recenterNonce: 0,
  followingPlayback: true,
  extraction: null,
  textPartial: false,
  engines: [],
  libraryLoading: false,
  libraryLoaded: false,
  libraryFailed: false,
  docLoading: false,
  openError: null,
  error: null,
  settings: null,
  synthesisProgress: {},
  generation: null,
  findingBooks: false,

  loadLibrary: async () => {
    set({ libraryLoading: true, error: null });
    const asked = get().currentDoc;
    try {
      const documents = await api.listDocuments();
      for (const d of documents) if (!ownDeletes.has(d.id)) trashedIds.delete(d.id); // restored elsewhere
      const shown = documents.map(withHeardPlace);
      const before = get().currentDoc;
      const open = openWithChoices(before, shown, asked);
      set({ documents: shown, currentDoc: open, libraryLoading: false, libraryLoaded: true, libraryFailed: false });
      // As in `updateDocumentDetails`: its parts are spoken differently now.
      if (before && open && open.language_override !== before.language_override) await get().onExtractDone(open.id);
      // As in `updateSettings`: a person leaves out something else than what is skipped.
      if (before && open && open.engine_id !== before.engine_id && [open.engine_id, before.engine_id].includes(RECORDING)) await get().refreshParts(open.id);
    } catch (err) {
      set({ error: String(err), libraryLoading: false, libraryLoaded: true, libraryFailed: true });
    }
  },

  loadTrash: async () => {
    const load = ++trashLoads;
    set({ trashLoading: true, error: null });
    try {
      const trash = await api.listTrash();
      // A later one is on its way: this answer can still have a deleted book.
      if (load === trashLoads) set({ trash, trashLoading: false });
    } catch (err) {
      if (load === trashLoads) set({ error: String(err), trashLoading: false });
    }
  },

  uploadAndTrack: async (file, once) => {
    const doc = await api.uploadDocument(file, once);
    set((s) => ({ documents: [doc, ...s.documents.filter((d) => d.id !== doc.id)], currentDoc: openWithChoices(s.currentDoc, [doc], s.currentDoc) }));
    return doc;
  },

  openDocument: async (id: string) => {
    openStartedAt = Date.now();
    // The open book, read in again. Its place moved along with its sentence:
    // the player's own is of the old text, and must not be saved over it.
    if (get().currentDocId === id && get().text) useAudioStore.getState().reset();
    set({ docLoading: true, error: null, openError: null, currentDocId: id, currentDoc: null, text: null, chunks: [], textPartial: false, extraction: null });
    // Asked for together when the library says the book is there. Not for one
    // that is still being read in: its text could be older than what `doc`
    // says about it.
    const bookText = () => Promise.all([api.getDocumentText(id), api.getDocumentChunks(id)]);
    const early = get().documents.find((d) => d.id === id)?.status === "ready" ? bookText() : null;
    early?.catch(() => {}); // it counts where it is awaited
    try {
      const doc = withHeardPlace(await api.getDocument(id));
      // Stale-response guard: the user may have clicked another document (or
      // closed this one) while we awaited; a late reply must not overwrite
      // the store that now belongs to the newer `currentDocId`.
      if (get().currentDocId !== id) return;
      trashedIds.delete(id); // it is there again: restored on another device
      set({ currentDoc: doc });
      if (isReadable(doc)) {
        const [text, chunksResp] = await (early ?? bookText());
        if (get().currentDocId !== id) return; // superseded while fetching text/chunks
        // The phone can have moved it since.
        const at = get().currentDoc?.position_sentence_id ?? null;
        set({
          text,
          chunks: chunksInUnits(chunksResp.chunks, text),
          readiness: chunksResp.readiness,
          textPartial: doc.status !== "ready",
          // Land on the saved position's OWN chapter, not always chapter 0 —
          // `TextView` only renders `currentChapterId`'s blocks, so without
          // this a saved position past chapter 1 has no matching
          // `[data-sentence-id]` element in the DOM at all: the highlighter
          // has nothing to highlight and the reader silently looks like it
          // reset to the start, even though `MediaElementEngine.primeAt()` (see
          // `PlayerContext`) correctly primed the *audio* position.
          currentChapterId:
            chapterIdForSentence(text, at) ??
            (!at && doc.start_chapter_id &&
            text.chapters.some((c) => c.id === doc.start_chapter_id)
              ? doc.start_chapter_id
              : null) ??
            text.chapters[0]?.id ??
            null,
          docLoading: false,
        });
      } else {
        set({ docLoading: false });
        // Best effort: without it the book just waits its turn.
        if (doc.status !== "failed") void api.readDocumentNext(id).catch(() => {});
      }
    } catch (err) {
      if (get().currentDocId !== id) return; // a superseded open's failure is irrelevant
      set({ openError: openErrorMessage(err), docLoading: false });
    }
  },

  ensureOpen: async (id: string) => {
    const s = get();
    if (s.currentDocId === id) {
      const errored = s.openError != null;
      const stuck = s.docLoading && Date.now() - openStartedAt > OPEN_TIMEOUT_MS;
      if (!errored && !stuck) return;
    }
    await get().openDocument(id);
  },

  closeDocument: () => {
    set({
      currentDocId: null,
      currentDoc: null,
      openError: null,
      docLoading: false,
      text: null,
      chunks: [],
      readiness: {},
      currentChapterId: null,
      extraction: null,
    });
  },

  removeDocument: async (id: string) => {
    ownDeletes.add(id);
    trashedIds.add(id);
    setTimeout(() => ownDeletes.delete(id), OWN_DELETE_MEMORY_MS);
    try {
      await api.deleteDocument(id);
    } catch (err) {
      ownDeletes.delete(id);
      trashedIds.delete(id);
      throw err;
    }
    set((s) => {
      const synthesisProgress = { ...s.synthesisProgress };
      delete synthesisProgress[id];
      return {
        documents: s.documents.filter((d) => d.id !== id),
        synthesisProgress,
        ...(s.currentDocId === id
          ? {
              currentDocId: null,
              currentDoc: null,
              text: null,
              chunks: [],
              readiness: {},
              currentChapterId: null,
              extraction: null,
            }
          : {}),
      };
    });
    // Keeps the Trash tab from showing stale data if it's opened right
    // after this delete -- same cost as the loadLibrary() round trip
    // elsewhere in this file.
    void get().loadTrash();
  },

  deleteForever: async (id: string) => {
    try {
      const left = await api.deleteForever(id);
      if (left) get().setNotice(`The book is deleted, but Kotoba couldn't delete its file “${left}” from your library folder.`);
    } catch (err) {
      // 404: gone already, which is what was asked for.
      if (!(err instanceof api.ApiError && err.status === 404)) {
        void get().loadTrash(); // restored elsewhere, perhaps
        throw err;
      }
    }
    set((s) => ({ trash: s.trash.filter((d) => d.id !== id) }));
    void get().loadTrash();
  },

  restoreDocument: async (id: string) => {
    await api.restoreDocument(id);
    trashedIds.delete(id);
    await Promise.all([get().loadLibrary(), get().loadTrash()]);
  },

  reextractDocument: async (id: string) => {
    const doc = await api.reextractDocument(id);
    set((s) => ({
      documents: s.documents.map((d) => (d.id === id ? doc : d)),
      ...(s.currentDocId === id ? { currentDoc: doc } : {}),
    }));

    // `App.tsx`'s own per-doc SSE subscription only covers `currentDocId`
    // -- re-extracting a document that ISN'T the one currently open (e.g.
    // from the Library list) would otherwise never see its `extracting`
    // status pill resolve once the background job finishes. This is a
    // second, one-shot subscription to the same events; `subscribeToEvents`
    // (`api/sse.ts`) ref-counts one shared `EventSource` per URL, so when
    // the doc IS open this is a cheap extra listener, not a duplicate
    // connection -- and `onExtractDone`/`onExtractFailed` are idempotent
    // (plain `documents` array updates) if both subscriptions fire.
    const sub = subscribeToEvents(docEventsUrl(id), {
      "extract.progress": (data: ExtractProgressEvent) =>
        get().onExtractProgress(id, data.stage, data.pct),
      "extract.done": (_data: ExtractDoneEvent) => {
        sub.close();
        void get().onExtractDone(id);
      },
      "extract.failed": (data: ExtractFailedEvent) => {
        sub.close();
        get().onExtractFailed(id, data.error);
      },
    });
  },

  setCurrentChapter: (chapterId: string) =>
    set((s) => ({ currentChapterId: chapterId, chapterNavNonce: s.chapterNavNonce + 1 })),

  setVisibleChapter: (chapterId: string) =>
    set((s) => (s.currentChapterId === chapterId ? s : { currentChapterId: chapterId })),

  setFocusMode: (on: boolean) => {
    storeFocusMode(on);
    set({ focusMode: on });
  },

  setSidebarCollapsed: (on: boolean) => {
    storeSidebarCollapsed(on);
    set({ sidebarCollapsed: on });
  },

  setFollowingPlayback: (on: boolean) => set((s) => (s.followingPlayback === on ? s : { followingPlayback: on })),

  requestRecenter: () => set((s) => ({ recenterNonce: s.recenterNonce + 1 })),

  updateSettings: async (update: DocumentSettingsUpdate) => {
    const id = get().currentDocId;
    if (!id) return;
    const before = get().currentDoc?.engine_id;
    const doc = await api.updateDocumentSettings(id, update);
    set((s) => ({
      // The user may have switched books while we awaited.
      currentDoc: s.currentDocId === id ? doc : s.currentDoc,
      documents: s.documents.map((d) => (d.id === id ? doc : d)),
    }));
    // What a person leaves out is something else than what is skipped.
    if (update.engine_id && [update.engine_id, before].includes(RECORDING)) await get().refreshParts(id);
  },

  updateDocumentSettingsById: async (id: string, update: DocumentSettingsUpdate) => {
    const doc = await api.updateDocumentSettings(id, update);
    set((s) => ({
      currentDoc: s.currentDocId === id ? doc : s.currentDoc,
      documents: s.documents.map((d) => (d.id === id ? doc : d)),
    }));
  },

  moveToLibrary: async (id: string) => {
    // The answer, not the next refetch: a book that was only opened is kept from here
    // on, and the reader stops saying it isn't in the library.
    const doc = await api.moveToLibrary(id);
    set((s) => ({
      currentDoc: s.currentDocId === id ? doc : s.currentDoc,
      documents: s.documents.map((d) => (d.id === id ? doc : d)),
    }));
  },

  keepDocument: async (id: string) => {
    if (get().settings?.library_folder_path) await get().moveToLibrary(id);
    else await get().updateDocumentSettingsById(id, { ephemeral: false });
  },

  updateDocumentDetails: async (id: string, update: DocumentDetailsUpdate) => {
    const doc = await api.updateDocumentDetails(id, update);
    set((s) => ({
      currentDoc: s.currentDocId === id ? doc : s.currentDoc,
      documents: s.documents.map((d) => (d.id === id ? doc : d)),
    }));
    // Another language changes how parts are spoken: the open book's chunks
    // and audio states are out of date.
    if (update.language !== undefined && get().currentDocId === id) await get().onExtractDone(id);
  },

  updatePosition: async (update: PositionUpdate) => {
    const id = get().currentDocId;
    if (!id) return;
    await get().updateDocumentPositionById(id, update);
  },

  updateDocumentPositionById: async (
    id: string,
    update: PositionUpdate,
    opts?: { keepalive?: boolean },
  ) => {
    if (trashedIds.has(id)) return undefined;
    const own: (typeof ownPositionWrites)[number] = {
      docId: id,
      sentenceId: update.position_sentence_id ?? null,
      offsetS: update.position_offset_s,
      at: Date.now(),
    };
    ownPositionWrites = [...ownPositionWrites.filter((w) => !w.answered || w.at >= own.at - OWN_ECHO_MS), own];
    let kept: Document;
    try {
      kept = await api.updateDocumentPosition(id, update, opts);
      own.answered = true;
      own.at = Date.now() - (own.kept ? OWN_ECHO_MS - KEPT_ECHO_MS : 0);
      // The api had a newer place and kept it: no echo will come either.
      if (kept.position_sentence_id !== own.sentenceId || Math.abs(kept.position_offset_s - own.offsetS) > 1e-3) ownPositionWrites = ownPositionWrites.filter((w) => w !== own);
    } catch (err) {
      ownPositionWrites = ownPositionWrites.filter((w) => w !== own); // no echo will come
      throw err;
    }
    const doc = withHeardPlace(kept);
    set((s) => ({
      // Same guard `updateDocumentSettingsById` uses: a save for a document
      // that is no longer the open one must update the library row without
      // dragging `currentDoc` back to it.
      currentDoc: s.currentDocId === id ? doc : s.currentDoc,
      documents: s.documents.map((d) => (d.id === id ? doc : d)),
    }));
    return kept;
  },

  onExtractProgress: (docId: string, stage: string, pct: number | null) => {
    if (get().currentDocId !== docId) return;
    set({ extraction: { stage, pct } });
  },

  completeText: async (docId: string) => {
    const growing = () => get().currentDocId === docId && (get().textPartial || get().currentDoc?.engine_id === RECORDING);
    if (!growing()) return;
    const doc = await api.getDocument(docId);
    if (doc.status === "failed") get().onExtractFailed(docId, doc.error ?? null);
    if (doc.status !== "ready") return;
    const [text, chunksResp] = await Promise.all([api.getDocumentText(docId), api.getDocumentChunks(docId)]);
    if (!growing()) return;
    // Not the rest of what is shown, but another text: a book that was read in
    // again (ADR 58). The player must not go on with the parts it had.
    // Also when only its sentences are split differently: the place is one of them.
    const says = (c: Chunk) => [c.text_hash, ...c.sentence_ids].join(" ");
    const parts = new Map(chunksResp.chunks.map((c) => [c.id, says(c)]));
    if (get().chunks.some((c) => parts.get(c.id) !== says(c))) return get().openDocument(docId);
    set((s) => ({
      currentDoc: doc,
      documents: s.documents.map((d) => (d.id === docId ? doc : d)),
      text,
      chunks: chunksInUnits(chunksResp.chunks, text),
      readiness: chunksResp.readiness,
      textPartial: false,
      extraction: null,
    }));
    void get().refreshSynthesisProgress(docId);
  },

  refreshVoice: async (docId: string) => {
    const { engine_id, voice_id, audio_mode, prepared_at } = await api.getDocument(docId);
    const now = { engine_id, voice_id, audio_mode, prepared_at };
    set((s) => ({
      currentDoc: s.currentDoc?.id === docId ? { ...s.currentDoc, ...now } : s.currentDoc,
      documents: s.documents.map((d) => (d.id === docId ? { ...d, ...now } : d)),
    }));
  },

  refreshParts: async (docId: string) => {
    if (get().currentDocId !== docId || !get().text) return;
    const { chunks, readiness } = await api.getDocumentChunks(docId);
    set((s) => {
      if (s.currentDocId !== docId) return s;
      const skipped = new Map(chunks.map((c) => [c.id, c.skipped ?? false]));
      const changed = s.chunks.some((c) => skipped.has(c.id) && skipped.get(c.id) !== (c.skipped ?? false));
      return {
        readiness,
        chunks: changed ? s.chunks.map((c) => ({ ...c, skipped: skipped.get(c.id) ?? c.skipped })) : s.chunks,
      };
    });
    void get().refreshSynthesisProgress(docId);
  },

  onExtractReadable: async (docId: string) => {
    try {
      const doc = await api.getDocument(docId);
      set((s) => ({ documents: s.documents.map((d) => (d.id === docId ? doc : d)) }));
    } catch {
      return; // it opens when the whole book is ready
    }
    if (get().currentDocId === docId && !get().text) await get().openDocument(docId);
  },

  onExtractDone: async (docId: string) => {
    // A book that is read by a person: its text can be made from the audio,
    // and grows while that is listened to.
    const open = get().currentDocId === docId;
    if (open && (get().textPartial || (get().text && get().currentDoc?.engine_id === RECORDING))) {
      try {
        await get().completeText(docId);
      } catch {
        // App.tsx tries again while `textPartial` is set.
      }
      return;
    }
    // The `extract.done` payload itself doesn't carry every field a
    // Library row needs (page_count/total_words in particular) — refetch
    // the full `Document` rather than patching in just `status`, so the
    // row picks up the real extracted title (`services/extraction.py`'s
    // `resolve_title`) instead of staying stuck on the upload filename
    // stem until the next full reload.
    try {
      const doc = await api.getDocument(docId);
      set((s) => ({
        documents: s.documents.map((d) => (d.id === docId ? doc : d)),
      }));
    } catch {
      // Refetch failed (e.g. the doc was deleted in the meantime) — at
      // least flip status locally so the row doesn't look stuck forever.
      set((s) => ({
        documents: s.documents.map((d) => (d.id === docId ? { ...d, status: "ready" } : d)),
      }));
    }
    if (get().currentDocId === docId) {
      // `openDocument` does its own `GET /api/docs/{id}` fetch and sets
      // `currentDoc` (plus text/chunks) from it, so this covers the
      // "merge into currentDoc" half without a third fetch here.
      set({ extraction: null });
      await get().openDocument(docId);
    }
  },

  onExtractFailed: (docId: string, error: string | null) => {
    set((s) => ({
      documents: s.documents.map((d) =>
        d.id === docId ? { ...d, status: "failed", error } : d,
      ),
      ...(s.currentDocId === docId
        ? { extraction: null, textPartial: false, currentDoc: s.currentDoc ? { ...s.currentDoc, status: "failed", error } : s.currentDoc }
        : {}),
    }));
  },

  onLibraryExtractProgress: (docId: string, stage: string, pct: number | null) => {
    foundStages.set(docId, { extract_stage: stage, extract_pct: pct });
    if (stageTimer) return; // goes along with the others
    const show = () => {
      if (foundStages.size === 0) return;
      const found = new Map(foundStages);
      foundStages.clear();
      set((s) => ({ documents: s.documents.map((d) => (found.has(d.id) ? { ...d, ...found.get(d.id) } : d)) }));
    };
    show();
    stageTimer = setTimeout(() => {
      stageTimer = undefined;
      show();
    }, 250);
  },

  onLibraryExtractDone: async (docId: string) => {
    foundStages.delete(docId);
    try {
      const doc = await api.getDocument(docId);
      set((s) => ({ documents: s.documents.map((d) => (d.id === docId ? doc : d)) }));
      // The open book says so itself (<DamagedTextNotice>).
      if (doc.text_damaged && get().currentDocId !== docId) set({ notice: `“${doc.title}”: ${DAMAGED_TEXT}` });
    } catch {
      // Refetch failed (e.g. the doc was deleted in the meantime) -- at
      // least flip status/clear progress locally, same fallback
      // `onExtractDone` uses.
      set((s) => ({
        documents: s.documents.map((d) =>
          d.id === docId ? { ...d, status: "ready", extract_stage: null, extract_pct: null } : d,
        ),
      }));
    }
  },

  onLibraryExtractFailed: (docId: string, error: string | null) => {
    foundStages.delete(docId);
    set((s) => ({
      documents: s.documents.map((d) =>
        d.id === docId ? { ...d, status: "failed", error, extract_stage: null, extract_pct: null } : d,
      ),
    }));
  },

  onCoverReady: (docId: string) => {
    set((s) => ({
      documents: s.documents.map((d) => (d.id === docId ? { ...d, has_cover: true } : d)),
    }));
  },

  onDocPreview: async (docId: string) => {
    let doc: Document;
    try {
      doc = await api.getDocument(docId);
    } catch {
      return; // deleted in the meantime
    }
    set((s) => {
      if (!s.documents.some((d) => d.id === docId)) {
        // Newest first, as the API lists them.
        const at = s.documents.findIndex((d) => d.created_at < doc.created_at);
        const i = at === -1 ? s.documents.length : at;
        return { documents: [...s.documents.slice(0, i), doc, ...s.documents.slice(i)] };
      }
      // Only what the preview found: an event that came in during the fetch
      // may have moved the status on.
      const { title, author, series, series_index, has_cover, cover_version } = doc;
      const found = { title, author, series, series_index, has_cover, cover_version };
      return {
        documents: s.documents.map((d) => (d.id === docId ? { ...d, ...found } : d)),
        currentDoc: s.currentDoc?.id === docId ? { ...s.currentDoc, ...found } : s.currentDoc,
      };
    });
  },

  lastDocPositionEvent: null,

  notice: null,
  setNotice: (notice) => set({ notice }),

  onDocDeleted: (docId: string) => {
    const s = get();
    const wasOpen = s.currentDocId === docId;
    trashedIds.add(docId);
    const known = s.documents.find((d) => d.id === docId) ?? (wasOpen ? s.currentDoc : null);
    const synthesisProgress = { ...s.synthesisProgress };
    delete synthesisProgress[docId];
    set({
      documents: s.documents.filter((d) => d.id !== docId),
      synthesisProgress,
      ...(wasOpen
        ? {
            currentDocId: null,
            currentDoc: null,
            openError: null,
            docLoading: false,
            text: null,
            chunks: [],
            readiness: {},
            currentChapterId: null,
            extraction: null,
          }
        : {}),
      ...(wasOpen && !isOwnDelete(docId) ? { notice: goneElsewhereMessage(known?.title) } : {}),
    });
    // The Trash tab, if it is showing, gains the book.
    void get().loadTrash();
    return wasOpen;
  },

  onDocRestored: async (_docId: string) => {
    await Promise.all([get().loadLibrary(), get().loadTrash()]);
  },

  onDocLearning: ({ doc_id, ...found }: DocLearningEvent) =>
    set((s) => ({
      currentDoc: s.currentDoc?.id === doc_id ? { ...s.currentDoc, ...found } : s.currentDoc,
      documents: s.documents.map((d) => (d.id === doc_id ? { ...d, ...found } : d)),
    })),

  onDocPosition: (evt: DocPositionEvent) => {
    // Here and not in the player: the echo of a save made as the book closed
    // comes when there is none, and must not be waited for once it is open again.
    const own = takeOwnPositionWrite(evt.doc_id, evt.position_sentence_id, evt.position_offset_s);
    heardPlaces.set(evt.doc_id, evt);
    set((s) => ({
      lastDocPositionEvent: own ? s.lastDocPositionEvent : evt,
      currentDoc: s.currentDoc?.id === evt.doc_id ? { ...s.currentDoc, ...placeOf(evt) } : s.currentDoc,
      documents: s.documents.map((d) => (d.id === evt.doc_id ? { ...d, ...placeOf(evt) } : d)),
    }));
  },

  loadEngines: async () => {
    try {
      const engines = await api.listEngines();
      set({ engines });
    } catch (err) {
      set({ error: String(err) });
    }
  },

  /** Merges an `engine.status` update into the engine list fetched via
   * `GET /api/engines` (by `id` — `engine.status`'s payload IS the same
   * merged-status dict `GET /api/engines` returns per engine, `voices`
   * included, so a full replace keeps everything — including the voice
   * list the picker/upload UI reads — in sync without a second fetch).
   * Inserts it outright if it arrives before that initial fetch completes. */
  applyEngineStatus: (evt: EngineStatusEvent) =>
    set((s) => {
      const idx = s.engines.findIndex((e) => e.id === evt.id);
      if (idx === -1) return { engines: [...s.engines, evt] };
      const next = s.engines.slice();
      next[idx] = evt;
      return { engines: next };
    }),

  refreshGeneration: async () => {
    try {
      const generation = await api.getGeneration();
      set({ generation });
    } catch {
      // Transient poll failure -- next interval/SSE-triggered refresh retries.
    }
  },

  applyGenerationState: (state: GenerationState) => set({ generation: state }),

  enqueueGeneration: async (docId: string, position?: number | null, fromPosition?: boolean) => {
    const generation = await api.enqueueGeneration(docId, position, fromPosition);
    const mark = (d: Document): Document => ({
      ...d,
      background_synthesis: true,
      audio_mode: "full",
      ...(fromPosition === undefined ? {} : { prepare_from_sentence_id: fromPosition ? d.position_sentence_id : null }),
    });
    set((s) => ({
      generation,
      documents: s.documents.map((d) => (d.id === docId ? mark(d) : d)),
      currentDoc: s.currentDoc?.id === docId ? mark(s.currentDoc) : s.currentDoc,
    }));
  },

  enqueueGenerationBatch: async (docIds: string[], position: number | null = null) => {
    const generation = await api.enqueueGenerationBatch(docIds, position);
    const ids = new Set(docIds);
    const mark = (d: Document): Document =>
      ids.has(d.id) ? { ...d, background_synthesis: true, audio_mode: "full" } : d;
    set((s) => ({
      generation,
      documents: s.documents.map(mark),
      currentDoc: s.currentDoc ? mark(s.currentDoc) : s.currentDoc,
    }));
  },

  setDownloadsPaused: async (paused: boolean) => {
    const generation = await api.setDownloadsPaused(paused);
    set({ generation });
  },

  retryGeneration: async (docId: string) => {
    const generation = await api.retryGeneration(docId);
    set({ generation });
  },

  dequeueGeneration: async (docId: string) => {
    const generation = await api.dequeueGeneration(docId);
    set((s) => ({
      generation,
      documents: s.documents.map((d) => (d.id === docId ? dequeued(d) : d)),
      currentDoc: s.currentDoc?.id === docId ? dequeued(s.currentDoc) : s.currentDoc,
    }));
  },

  setAudioMode: async (docId: string, mode: AudioMode) => {
    const patch = (fn: (d: Document) => Document) =>
      set((s) => ({
        documents: s.documents.map((d) => (d.id === docId ? fn(d) : d)),
        currentDoc: s.currentDoc?.id === docId ? fn(s.currentDoc) : s.currentDoc,
      }));
    const previous = [get().currentDoc, ...get().documents].find((d) => d?.id === docId);
    patch((d) => ({ ...d, audio_mode: mode, background_synthesis: mode === "full" }));
    try {
      const doc = await api.setAudioMode(docId, mode);
      patch(() => doc);
      void get().refreshGeneration();
    } catch (err) {
      if (previous) {
        patch((d) => ({ ...d, audio_mode: previous.audio_mode, background_synthesis: previous.background_synthesis }));
      }
      throw err;
    }
  },

  prepareGenerationNow: async (docId: string) => {
    const generation = await api.prepareGenerationNow(docId);
    set({ generation });
  },

  reorderGeneration: async (docIds: string[]) => {
    const generation = await api.reorderGeneration(docIds);
    set({ generation });
  },

  loadSettings: async () => {
    try {
      const settings = await api.getSettings();
      set({ settings });
    } catch (err) {
      set({ error: String(err) });
    }
  },

  toggleFavouriteVoice: async (engineId: string, voiceId: string) => {
    const before = get().settings;
    if (!before) return;
    const current = before.favourite_voices ?? [];
    const without = current.filter((f) => f.engine_id !== engineId || f.voice_id !== voiceId);
    const favourite_voices =
      without.length < current.length ? without : [...current, { engine_id: engineId, voice_id: voiceId }];
    set({ settings: { ...before, favourite_voices } });
    try {
      await api.updateSettings({ favourite_voices });
    } catch (err) {
      const now = get().settings;
      if (now?.favourite_voices === favourite_voices) set({ settings: { ...now, favourite_voices: current } });
      set({ error: String(err) });
    }
  },

  saveSettings: async (update: SettingsUpdate) => {
    const settings = await api.updateSettings(update);
    set({ settings });
    // start_sentence_id/start_chapter_id on every document depend on it.
    if (update.start_at_body !== undefined) {
      await get().loadLibrary();
      const id = get().currentDocId;
      const fresh = id ? get().documents.find((d) => d.id === id) : undefined;
      if (fresh) set({ currentDoc: fresh });
    }
  },

  refreshSynthesisProgress: async (docId: string) => {
    try {
      const progress = await api.getSynthesisProgress(docId);
      // Not in one line: that writes to the `foundProgress` from before the
      // request, which `show` has replaced in the meantime.
      foundProgress[docId] = progress;
      if (progressTimer) return; // goes along with the others
      const show = () => {
        const found = foundProgress;
        foundProgress = {};
        // Gone in the meantime: not back in.
        for (const id of trashedIds) delete found[id];
        if (Object.keys(found).length > 0) set((s) => ({ synthesisProgress: { ...s.synthesisProgress, ...found } }));
      };
      show();
      progressTimer = setTimeout(() => {
        progressTimer = undefined;
        show();
      }, 250);
    } catch {
      // Transient poll failure -- next interval/SSE-triggered refresh retries.
    }
  },
}));
