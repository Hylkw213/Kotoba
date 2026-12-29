import { beforeEach, describe, expect, it, vi } from "vitest";
import type { Document } from "../api/types";
import { useReaderStore } from "./reader";
import { addAndOpen, fileProblem, runSummary, useUploadsStore } from "./uploads";

const file = (name: string, type = "") => new File(["x"], name, { type });
const doc = (id: string) => ({ id }) as Document;

let inFlight = 0;
let most = 0;
let release: (() => void)[] = [];
beforeEach(() => {
  inFlight = 0;
  most = 0;
  release = [];
  useUploadsStore.setState({ done: 0, total: 0, running: false, run: { added: [], failed: [] } });
});

/** An upload that waits until the test lets it finish, counting how many run at once. */
function slowUploads(fail: Set<string> = new Set()) {
  useReaderStore.setState({
    uploadAndTrack: vi.fn(async (f: File) => {
      inFlight++;
      most = Math.max(most, inFlight);
      await new Promise<void>((r) => release.push(r));
      inFlight--;
      if (fail.has(f.name)) throw new Error("not a valid EPUB");
      return doc(f.name);
    }),
  } as never);
}

async function finishAll(): Promise<void> {
  for (let i = 0; i < 200 && (useUploadsStore.getState().running || release.length); i++) {
    await Promise.resolve();
    release.shift()?.();
    await new Promise((r) => setTimeout(r, 0));
  }
}

describe("upload queue", () => {
  it("reads in every file, one at a time, and sums them up", async () => {
    slowUploads(new Set(["bad.epub"]));
    const files = [...Array.from({ length: 49 }, (_, i) => file(`b${i}.epub`)), file("bad.epub"), file("old.doc")];
    const done = useUploadsStore.getState().addFiles(files);
    expect(useUploadsStore.getState()).toMatchObject({ running: true, total: 51 });
    await finishAll();
    const run = await done;
    expect(most).toBe(1);
    expect(run.added).toHaveLength(49);
    expect(run.failed.map((f) => f.name)).toEqual(["bad.epub", "old.doc"]);
    expect(useUploadsStore.getState()).toMatchObject({ running: false, done: 51, total: 51 });
    expect(runSummary(useUploadsStore.getState().run)).toBe(
      "Added 49 books. 2 files couldn't be read: bad.epub (not a valid EPUB); old.doc (Old Word documents (.doc) can't be read. Save it as .docx first).",
    );
  });

  it("queues a second drop behind the first, in the same run", async () => {
    slowUploads();
    const first = useUploadsStore.getState().addFiles([file("a.epub"), file("b.epub")]);
    const second = useUploadsStore.getState().addFiles([file("c.epub")]);
    expect(useUploadsStore.getState().total).toBe(3);
    await finishAll();
    expect((await first).added.map((d) => d.id)).toEqual(["a.epub", "b.epub"]);
    expect((await second).added.map((d) => d.id)).toEqual(["c.epub"]);
    expect(most).toBe(1);
    expect(useUploadsStore.getState().run.added).toHaveLength(3);
  });

  it("opens a single file that was read in, but not one of several", async () => {
    slowUploads();
    const open = vi.fn();
    const one = addAndOpen([file("a.epub")], open);
    await finishAll();
    await one;
    expect(open).toHaveBeenCalledWith("a.epub");
    open.mockClear();
    const two = addAndOpen([file("a.epub"), file("b.epub")], open);
    await finishAll();
    await two;
    expect(open).not.toHaveBeenCalled();
  });
});

describe("runSummary", () => {
  it("gives only the reason for a single file that failed", () => {
    expect(runSummary({ added: [], failed: [{ name: "x.doc", reason: "Nope." }] })).toBe("Nope.");
  });

  it("says nothing for an empty run", () => {
    expect(runSummary({ added: [], failed: [] })).toBeNull();
  });
});

describe("fileProblem", () => {
  it("accepts known formats by name or type, and refuses .doc and others", () => {
    expect(fileProblem(file("a.EPUB"))).toBeNull();
    expect(fileProblem(file("noext", "application/pdf"))).toBeNull();
    expect(fileProblem(file("a.doc"))).toMatch(/\.docx/);
    expect(fileProblem(file("a.png", "image/png"))).toMatch(/Only PDF/);
    expect(fileProblem(new File([], "a.md"))).toBe("This file is empty.");
  });
});
