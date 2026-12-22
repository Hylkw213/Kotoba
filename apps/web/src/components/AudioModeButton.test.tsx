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

function menu(): HTMLElement | null {
  return container.querySelector('[role="menu"]');
}

function item(name: string): HTMLButtonElement {
  return Array.from(container.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]')).find((b) =>
    b.textContent?.startsWith(name),
  )!;
}

async function openMenu() {
  await click();
}

function modeCalls() {
  return fetchMock.mock.calls.filter((c) => c[0] === "/api/docs/doc-a/audio-mode");
}

describe("AudioModeButton", () => {
  it("labels the button with the current mode and opens a menu", () => {
    expect(button().getAttribute("aria-label")).toBe("Audio isn't kept (Stream) — change what happens to this book's audio");
    expect(button().getAttribute("aria-haspopup")).toBe("menu");
    expect(button().getAttribute("aria-expanded")).toBe("false");
  });

  it("opens the menu on click without changing the mode", async () => {
    await openMenu();
    expect(menu()).not.toBeNull();
    expect(button().getAttribute("aria-expanded")).toBe("true");
    expect(modeCalls()).toHaveLength(0);
    expect(useReaderStore.getState().currentDoc?.audio_mode).toBe("stream");
    expect(container.querySelector(".reader-audio-caption")).toBeNull();
    // a second click only closes it
    await click();
    expect(menu()).toBeNull();
    expect(modeCalls()).toHaveLength(0);
  });

  it("marks the current mode aria-checked", async () => {
    await openMenu();
    expect(item("Stream").getAttribute("aria-checked")).toBe("true");
    expect(item("Save").getAttribute("aria-checked")).toBe("false");
    expect(item("Full").getAttribute("aria-checked")).toBe("false");
  });

  it("applies a chosen mode, calls the api, shows the caption and closes", async () => {
    respond("full");
    await openMenu();
    await act(async () => item("Full").click());
    const call = modeCalls().find((c) => JSON.parse(String(c[1]?.body)).mode === "full");
    expect(call).toBeTruthy();
    expect(call?.[1]?.method).toBe("POST");
    expect(useReaderStore.getState().currentDoc?.audio_mode).toBe("full");
    expect(container.querySelector(".reader-audio-caption")?.textContent).toBe(AUDIO_MODE_CAPTION.full);
    expect(menu()).toBeNull();
  });

  it("choosing Stream from another mode calls the api with stream", async () => {
    useReaderStore.setState({ currentDoc: { ...doc, audio_mode: "save" } as Document });
    respond("stream");
    await openMenu();
    await act(async () => item("Stream").click());
    expect(modeCalls().some((c) => JSON.parse(String(c[1]?.body)).mode === "stream")).toBe(true);
    expect(useReaderStore.getState().currentDoc?.audio_mode).toBe("stream");
  });

  it("choosing the current mode just closes: no call, no caption", async () => {
    await openMenu();
    await act(async () => item("Stream").click());
    expect(menu()).toBeNull();
    expect(modeCalls()).toHaveLength(0);
    expect(container.querySelector(".reader-audio-caption")).toBeNull();
  });

  it("closes on Escape and returns focus to the button", async () => {
    await openMenu();
    await act(async () => {
      item("Stream").dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    });
    expect(menu()).toBeNull();
    expect(document.activeElement).toBe(button());
    expect(modeCalls()).toHaveLength(0);
  });

  it("closes on an outside click", async () => {
    await openMenu();
    await act(async () => {
      document.body.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
    });
    expect(menu()).toBeNull();
    expect(modeCalls()).toHaveLength(0);
  });

  it("moves between items with the arrow keys", async () => {
    await openMenu();
    expect(document.activeElement).toBe(item("Stream"));
    await act(async () => {
      item("Stream").dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowDown", bubbles: true }));
    });
    expect(document.activeElement).toBe(item("Save"));
    await act(async () => {
      item("Save").dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowUp", bubbles: true }));
    });
    expect(document.activeElement).toBe(item("Stream"));
  });

  it("hides the caption after ~2.5 s", async () => {
    respond("save");
    await openMenu();
    await act(async () => item("Save").click());
    expect(container.querySelector(".reader-audio-caption")).not.toBeNull();
    await act(async () => {
      vi.advanceTimersByTime(2600);
    });
    expect(container.querySelector(".reader-audio-caption")).toBeNull();
  });

  it("reverts and shows an error notice when the call fails", async () => {
    respond("fail");
    await openMenu();
    await act(async () => item("Save").click());
    expect(useReaderStore.getState().currentDoc?.audio_mode).toBe("stream");
    const caption = container.querySelector(".reader-audio-caption");
    expect(caption?.getAttribute("role")).toBe("alert");
    expect(caption?.textContent).toMatch(/Couldn't change the audio mode/);
  });
});
