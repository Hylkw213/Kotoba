import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { FailedPart, GenerationItem } from "../api/types";
import { FailedPartsDialog, buildFailureReport } from "./FailedPartsDialog";

const h = vi.hoisted(() => ({ failures: vi.fn(), location: vi.fn() }));
vi.mock("../api/client", () => ({
  getSynthesisFailures: (...a: unknown[]) => h.failures(...a),
  getLogsLocation: () => h.location(),
}));

const item: GenerationItem = {
  doc_id: "d1", title: "The Cauldron", position: 0, state: "failed", engine_id: "kokoro", voice_id: "af_heart",
  total: 6112, ready: 6109, failed: 3, fraction: 0.99, remaining: 3, eta_s: null, waits_for_voice: false,
};
const parts: FailedPart[] = [
  { chunk_id: "c1", index: 4, chapter_title: "Chapter 1", text: "Hello\n  world", error: "HTTPStatusError: 400 | engine said: too long", attempts: 5, updated_at: null },
  { chunk_id: "c2", index: 9, chapter_title: null, text: "More", error: null, attempts: 1, updated_at: null },
];
const location = { dir: "/home/u/.local/share/kotoba/logs", files: ["api.log"], version: "0.1.0" };

describe("buildFailureReport", () => {
  it("includes version, engine, voice, book, and each part's text and error", () => {
    const text = buildFailureReport({ item, parts, location });
    expect(text).toContain("App version: 0.1.0");
    expect(text).toContain("Engine: kokoro, voice: af_heart");
    expect(text).toContain("Book: The Cauldron (d1)");
    expect(text).toContain("3 of 6112 parts failed, 6109 prepared");
    expect(text).toContain("Logs: /home/u/.local/share/kotoba/logs");
    expect(text).toContain("Part 5, Chapter 1 (c1), 5 attempts");
    expect(text).toContain("Text: Hello world");
    expect(text).toContain("Error: HTTPStatusError: 400 | engine said: too long");
    expect(text).toContain("Part 10 (c2), 1 attempt\n");
    expect(text).toContain("Error: no error recorded");
  });
  it("copes with an unknown location", () => {
    expect(buildFailureReport({ item, parts: [], location: null })).toContain("App version: unknown");
  });
});

describe("FailedPartsDialog", () => {
  let root: Root;
  let container: HTMLDivElement;
  const onClose = vi.fn();
  const writeText = vi.fn().mockResolvedValue(undefined);

  beforeEach(() => {
    h.failures.mockReset().mockResolvedValue(parts);
    h.location.mockReset().mockResolvedValue(location);
    writeText.mockClear();
    onClose.mockClear();
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    delete window.kotobaDesktop;
  });

  const mount = async () => {
    await act(async () => root.render(<FailedPartsDialog item={item} onClose={onClose} />));
  };
  const btn = (t: string) => [...container.querySelectorAll("button")].find((b) => b.textContent === t)!;

  it("lists parts, and Copy report writes the plain-text report", async () => {
    await mount();
    expect(container.textContent).toContain("Chapter 1, part 5");
    expect(container.textContent).toContain("No error was recorded.");
    await act(async () => btn("Copy report").click());
    expect(writeText).toHaveBeenCalledTimes(1);
    expect(writeText.mock.calls[0][0]).toContain("Error: HTTPStatusError: 400");
    expect(container.textContent).toContain("Report copied");
  });

  it("opens the log folder through the desktop bridge only when present", async () => {
    await mount();
    expect(btn("Open log folder")).toBeUndefined();
    expect(container.textContent).toContain("Logs are in /home/u/.local/share/kotoba/logs");
    act(() => root.unmount());
    root = createRoot(container);

    const open = vi.fn().mockResolvedValue("");
    window.kotobaDesktop = { pickFolder: vi.fn(), openLogFolder: open };
    await mount();
    await act(async () => btn("Open log folder").click());
    expect(open).toHaveBeenCalledTimes(1);
  });

  it("Escape and Close both close", async () => {
    await mount();
    await act(async () => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape" }));
    });
    expect(onClose).toHaveBeenCalledTimes(1);
    await act(async () => btn("Close").click());
    expect(onClose).toHaveBeenCalledTimes(2);
  });

  it("shows the load error", async () => {
    h.failures.mockRejectedValue(new Error("nope"));
    await mount();
    expect(container.querySelector('[role="alert"]')!.textContent).toBe("nope");
  });
});
