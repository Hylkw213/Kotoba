/** #264: a book trashed or restored on another client (the phone) reaches
 * this window through `doc.deleted` / `doc.restored`. */
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { BOOK_GONE_MESSAGE, useReaderStore } from "./reader";
import { handleDocDeleted } from "../player/hooks/useDocRemovedSync";
import { createPlayerRuntime, type PlayerRuntime } from "../player/playerRuntime";
import type { Document } from "../api/types";

const doc = (id: string, title = id): Document =>
  ({ id, title, status: "ready", deleted_at: null, ephemeral: false }) as unknown as Document;

const originalFetch = globalThis.fetch;

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
}

beforeEach(() => {
  window.location.hash = "";
  useReaderStore.setState({
    documents: [doc("doc-a", "Jekyll and Hyde"), doc("doc-b")],
    trash: [],
    currentDocId: null,
    currentDoc: null,
    text: null,
    chunks: [],
    openError: null,
    notice: null,
    synthesisProgress: {},
  });
  // `loadTrash` / `loadLibrary` after the event.
  globalThis.fetch = vi.fn(async () => json([])) as unknown as typeof fetch;
});

afterEach(() => {
  globalThis.fetch = originalFetch;
});

function playingRuntime(docId: string): { rt: PlayerRuntime; pause: ReturnType<typeof vi.fn> } {
  const rt = createPlayerRuntime();
  const pause = vi.fn();
  rt.docId = docId;
  rt.engine = { pause, getState: () => "playing" } as unknown as PlayerRuntime["engine"];
  return { rt, pause };
}

describe("doc.deleted from another device", () => {
  it("drops the card of a book that isn't open, without a message", () => {
    handleDocDeleted(createPlayerRuntime(), "doc-b");
    const s = useReaderStore.getState();
    expect(s.documents.map((d) => d.id)).toEqual(["doc-a"]);
    expect(s.notice).toBeNull();
  });

  it("stops and closes the book that is open and playing, and says why", () => {
    window.location.hash = "#doc/doc-a";
    useReaderStore.setState({ currentDocId: "doc-a", currentDoc: doc("doc-a", "Jekyll and Hyde") });
    const { rt, pause } = playingRuntime("doc-a");

    handleDocDeleted(rt, "doc-a");

    const s = useReaderStore.getState();
    expect(pause).toHaveBeenCalled();
    expect(s.currentDocId).toBeNull();
    expect(s.currentDoc).toBeNull();
    expect(s.documents.map((d) => d.id)).toEqual(["doc-b"]);
    expect(s.notice).toBe("\u201cJekyll and Hyde\u201d was moved to the Trash on another device.");
    expect(window.location.hash).toBe("");
  });

  it("leaves a different playing book alone", () => {
    useReaderStore.setState({ currentDocId: "doc-a", currentDoc: doc("doc-a") });
    const { rt, pause } = playingRuntime("doc-a");

    handleDocDeleted(rt, "doc-b");

    expect(pause).not.toHaveBeenCalled();
    expect(useReaderStore.getState().currentDocId).toBe("doc-a");
  });

  it("is quiet about this window's own delete, even if the echo comes first", async () => {
    useReaderStore.setState({ currentDocId: "doc-a", currentDoc: doc("doc-a") });
    let answer!: () => void;
    globalThis.fetch = vi.fn((_url: RequestInfo | URL, init?: RequestInit) =>
      init?.method === "DELETE"
        ? new Promise<Response>((resolve) => (answer = () => resolve(new Response(null, { status: 204 }))))
        : Promise.resolve(json([])),
    ) as unknown as typeof fetch;

    const removing = useReaderStore.getState().removeDocument("doc-a");
    await vi.waitFor(() => expect(answer).toBeDefined());
    handleDocDeleted(createPlayerRuntime(), "doc-a"); // the SSE echo, before the DELETE answers
    answer();
    await removing;

    const s = useReaderStore.getState();
    expect(s.notice).toBeNull();
    expect(s.currentDocId).toBeNull();
    expect(s.documents.map((d) => d.id)).toEqual(["doc-b"]);
  });
});

describe("doc.restored", () => {
  it("brings the card back by refetching the library and the Trash", async () => {
    globalThis.fetch = vi.fn(async (url: RequestInfo | URL) =>
      String(url).includes("/trash") ? json([]) : json([doc("doc-a"), doc("doc-b"), doc("doc-c")]),
    ) as unknown as typeof fetch;

    await useReaderStore.getState().onDocRestored("doc-c");

    expect(useReaderStore.getState().documents.map((d) => d.id)).toEqual(["doc-a", "doc-b", "doc-c"]);
  });
});

describe("opening a book that is gone", () => {
  it("says so in plain words, not the api's raw detail", async () => {
    globalThis.fetch = vi.fn(async () => json({ detail: "document 'doc-gone' not found" }, 404)) as unknown as typeof fetch;

    await useReaderStore.getState().openDocument("doc-gone");

    expect(useReaderStore.getState().openError).toBe(BOOK_GONE_MESSAGE);
  });
});
