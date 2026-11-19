import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api/client";
import { useReaderStore } from "./reader";
import type { Document } from "../api/types";

vi.mock("../api/client");

function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((r) => (resolve = r));
  return { promise, resolve };
}

const doc = (id: string) => ({ id, title: id, status: "extracting" }) as unknown as Document;

describe("openDocument stale-response guard", () => {
  beforeEach(() => {
    useReaderStore.setState({ currentDocId: null, currentDoc: null, text: null, chunks: [], error: null });
  });

  it("ignores a late reply for a document that was superseded", async () => {
    const a = deferred<Document>();
    vi.mocked(api.getDocument).mockImplementation((id) =>
      id === "A" ? a.promise : Promise.resolve(doc("B")),
    );
    const openA = useReaderStore.getState().openDocument("A");
    await useReaderStore.getState().openDocument("B");
    expect(useReaderStore.getState().currentDoc?.id).toBe("B");

    a.resolve(doc("A")); // A arrives late
    await openA;
    expect(useReaderStore.getState().currentDocId).toBe("B");
    expect(useReaderStore.getState().currentDoc?.id).toBe("B");
  });

  it("ignores a late failure for a superseded document", async () => {
    vi.mocked(api.getDocument).mockImplementation((id) =>
      id === "A" ? Promise.reject(new Error("boom")) : Promise.resolve(doc("B")),
    );
    const openA = useReaderStore.getState().openDocument("A");
    await useReaderStore.getState().openDocument("B");
    await openA;
    expect(useReaderStore.getState().error).toBeNull();
  });
});
