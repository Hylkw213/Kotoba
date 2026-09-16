import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { VoiceUpload } from "./VoiceUpload";

/** Minimal fake standing in for the browser's `MediaRecorder` (jsdom
 * doesn't implement it) — just enough surface for `VoiceUpload` to drive:
 * `start()`/`stop()`, `state`, and the `ondataavailable`/`onstop`
 * callbacks it assigns. */
class FakeMediaRecorder {
  static instances: FakeMediaRecorder[] = [];
  state: "inactive" | "recording" = "inactive";
  mimeType = "audio/webm";
  ondataavailable: ((e: { data: { size: number } }) => void) | null = null;
  onstop: (() => void) | null = null;
  stop = vi.fn(() => {
    this.state = "inactive";
    this.onstop?.();
  });
  constructor(public stream: MediaStream) {
    FakeMediaRecorder.instances.push(this);
  }
  start(): void {
    this.state = "recording";
  }
}

describe("VoiceUpload unmount cleanup", () => {
  let root: Root;
  let container: HTMLDivElement;
  let trackStop: ReturnType<typeof vi.fn>;
  let originalMediaRecorder: unknown;
  let originalMediaDevices: unknown;

  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);

    FakeMediaRecorder.instances = [];
    trackStop = vi.fn();
    const fakeStream = { getTracks: () => [{ stop: trackStop }] } as unknown as MediaStream;

    originalMediaRecorder = (globalThis as unknown as { MediaRecorder?: unknown }).MediaRecorder;
    originalMediaDevices = navigator.mediaDevices;
    (globalThis as unknown as { MediaRecorder: unknown }).MediaRecorder = FakeMediaRecorder;
    Object.defineProperty(navigator, "mediaDevices", {
      value: { getUserMedia: vi.fn().mockResolvedValue(fakeStream) },
      configurable: true,
    });
  });

  afterEach(() => {
    root.unmount();
    container.remove();
    (globalThis as unknown as { MediaRecorder: unknown }).MediaRecorder = originalMediaRecorder;
    Object.defineProperty(navigator, "mediaDevices", { value: originalMediaDevices, configurable: true });
  });

  async function startRecordingViaUi(): Promise<FakeMediaRecorder> {
    await act(async () => {
      root.render(<VoiceUpload engineId="chatterbox" />);
    });
    const recordButton = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Record"),
    ) as HTMLButtonElement;
    await act(async () => {
      recordButton.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
      await Promise.resolve();
      await Promise.resolve();
    });
    const recorder = FakeMediaRecorder.instances[0];
    expect(recorder).toBeTruthy();
    return recorder;
  }

  it("stops the recorder and releases the mic stream on unmount mid-recording", async () => {
    const recorder = await startRecordingViaUi();
    expect(recorder.state).toBe("recording");
    expect(trackStop).not.toHaveBeenCalled();

    await act(async () => {
      root.unmount();
    });

    expect(recorder.stop).toHaveBeenCalled();
    expect(trackStop).toHaveBeenCalled();
  });

  it("clears the elapsed-time interval on unmount", async () => {
    const clearIntervalSpy = vi.spyOn(window, "clearInterval");
    await startRecordingViaUi(); // starts the 100ms elapsed-time interval

    await act(async () => {
      root.unmount();
    });

    expect(clearIntervalSpy).toHaveBeenCalled();
    clearIntervalSpy.mockRestore();
  });

  it("also stops the mic stream tracks via the normal stop-recording button path", async () => {
    const recorder = await startRecordingViaUi();
    const stopButton = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("Stop"),
    ) as HTMLButtonElement;

    await act(async () => {
      stopButton.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });

    expect(recorder.stop).toHaveBeenCalled();
    expect(trackStop).toHaveBeenCalled();
  });
});
