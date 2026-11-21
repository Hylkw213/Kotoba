import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AudioMode, Document } from "../api/types";
import { useReaderStore } from "../store/reader";
import { AudioModeButton, AudioModeCaption, AUDIO_MODE_CAPTION, useAudioModeToggle } from "./AudioModeButton";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const doc = { id: "doc-a", title: "A", audio_mode: "stream", background_synthesis: false } as unknown as Document;

function Harness() {
  const mode = useReaderStore((s) => s.currentDoc?.audio_mode);
  const toggle = useAudioModeToggle("doc-a", mode);
  return (
    <div>
      {toggle && <AudioModeButton toggle={toggle} />}
      <AudioModeCaption caption={toggle?.caption ?? null} />
    </div>
  );
}

let container: HTMLDivElement;
let root: Root;
let fetchMock: ReturnType<typeof vi.fn>;

function button(): HTMLButtonElement {
  return container.querySelector("button.reader-audio-mode-button") as HTMLButtonElement;
}

async function click() {
  await act(async () => {
    button().click();
  });
}

function respond(mode: AudioMode | "fail") {
  fetchMock.mockImplementation(async (_url: string, init?: RequestInit) => {
    if (mode === "fail") return new Response("{}", { status: 500 });
    const body = JSON.parse(String(init?.body)) as { mode: AudioMode };
    return new Response(JSON.stringify({ ...doc, audio_mode: body.mode }), { status: 200 });
  });
}

beforeEach(async () => {
  vi.useFakeTimers();
  fetchMock = vi.fn(async (url: string) =>
    String(url).startsWith("/api/generation")
      ? new Response("{}", { status: 200 })
      : new Response(JSON.stringify(doc), { status: 200 }),
  );
  globalThis.fetch = fetchMock as unknown as typeof fetch;
  useReaderStore.setState({ currentDoc: doc, documents: [doc] });
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  await act(async () => root.render(<Harness />));
});

afterEach(async () => {
  await act(async () => root.unmount());
  container.remove();
  vi.useRealTimers();
});

describe("AudioModeButton", () => {
  it("describes the current mode and what a click does", () => {
    expect(button().getAttribute("aria-label")).toBe(
      "Audio: Stream — listen only, audio isn't kept. Click for Save",
    );
  });

  it("cycles stream -> save -> full -> stream, calling the api and showing the caption", async () => {
    for (const next of ["save", "full", "stream"] as const) {
      respond(next);
      await click();
      const call = fetchMock.mock.calls.find(
        (c) => c[0] === "/api/docs/doc-a/audio-mode" && JSON.parse(String(c[1]?.body)).mode === next,
      );
      expect(call).toBeTruthy();
      expect(call?.[1]?.method).toBe("POST");
      expect(useReaderStore.getState().currentDoc?.audio_mode).toBe(next);
      expect(container.querySelector(".reader-audio-caption")?.textContent).toBe(AUDIO_MODE_CAPTION[next]);
    }
  });

  it("hides the caption after ~2.5 s", async () => {
    respond("save");
    await click();
    expect(container.querySelector(".reader-audio-caption")).not.toBeNull();
    await act(async () => {
      vi.advanceTimersByTime(2600);
    });
    expect(container.querySelector(".reader-audio-caption")).toBeNull();
  });

  it("reverts and shows an error notice when the call fails", async () => {
    respond("fail");
    await click();
    expect(useReaderStore.getState().currentDoc?.audio_mode).toBe("stream");
    const caption = container.querySelector(".reader-audio-caption");
    expect(caption?.getAttribute("role")).toBe("alert");
    expect(caption?.textContent).toMatch(/Couldn't change the audio mode/);
  });
});
