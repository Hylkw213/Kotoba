import { beforeEach, describe, expect, it } from "vitest";
import { useReaderStore } from "./reader";
import type { Document } from "../api/types";

const baseDoc: Document = {
  id: "doc-a",
  title: "A",
  filename: "a.pdf",
  page_count: null,
  status: "extracting",
  error: null,
  created_at: "2026-01-01T00:00:00Z",
  engine_id: null,
  voice_id: null,
  speed: 1,
  skip_captions: false,
  skip_footnotes: false,
  skip_tables: false,
  position_sentence_id: null,
  position_offset_s: 0,
  total_words: null,
};

function resetStore() {
  useReaderStore.setState({
    documents: [],
    currentDocId: null,
    currentDoc: null,
    text: null,
    chunks: [],
    readiness: {},
    currentChapterId: null,
    extraction: null,
    engineStatuses: [],
    libraryLoading: false,
    docLoading: false,
    error: null,
  });
}

describe("useReaderStore", () => {
  beforeEach(resetStore);

  it("setCurrentChapter updates currentChapterId", () => {
    useReaderStore.getState().setCurrentChapter("ch-1");
    expect(useReaderStore.getState().currentChapterId).toBe("ch-1");
  });

  it("onExtractProgress only tracks progress for the open document", () => {
    useReaderStore.setState({ currentDocId: "doc-a" });

    useReaderStore.getState().onExtractProgress("doc-b", "blocks", 50);
    expect(useReaderStore.getState().extraction).toBeNull();

    useReaderStore.getState().onExtractProgress("doc-a", "blocks", 50);
    expect(useReaderStore.getState().extraction).toEqual({ stage: "blocks", pct: 50 });
  });

  it("onExtractFailed marks the matching document failed with its error", () => {
    useReaderStore.setState({ documents: [baseDoc] });

    useReaderStore.getState().onExtractFailed("doc-a", "boom");

    const doc = useReaderStore.getState().documents.find((d) => d.id === "doc-a");
    expect(doc?.status).toBe("failed");
    expect(doc?.error).toBe("boom");
  });

  it("removeDocument-style state reset clears the open document when it matches", () => {
    useReaderStore.setState({
      documents: [baseDoc],
      currentDocId: "doc-a",
      currentDoc: baseDoc,
    });

    useReaderStore.getState().closeDocument();

    expect(useReaderStore.getState().currentDocId).toBeNull();
    expect(useReaderStore.getState().currentDoc).toBeNull();
    expect(useReaderStore.getState().text).toBeNull();
  });
});
