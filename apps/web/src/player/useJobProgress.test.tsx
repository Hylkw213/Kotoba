import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api/client";
import { useJobProgress } from "./useJobProgress";

vi.mock("../api/client");
vi.mock("../api/sse", () => ({
  docEventsUrl: (id: string) => `/e/${id}`,
  subscribeToEvents: vi.fn(() => ({ close: vi.fn() })),
}));

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

function renderHook(enabled: boolean) {
  function H() {
    useJobProgress("d", "j", null, enabled);
    return null;
  }
  const root = createRoot(document.createElement("div"));
  act(() => root.render(<H />));
  return { unmount: () => act(() => root.unmount()) };
}

describe("useJobProgress", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("stops polling when unmounted while a poll is in flight", async () => {
    let resolve!: (j: unknown) => void;
    vi.mocked(api.getJob).mockImplementation(() => new Promise((r) => (resolve = r)) as never);
    const { unmount } = renderHook(true);
    await act(async () => {
      vi.advanceTimersByTime(2000); // poll starts, awaiting getJob
    });
    expect(api.getJob).toHaveBeenCalledTimes(1);
    unmount();
    await act(async () => {
      resolve({ progress: 50, message: "x" });
    });
    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });
    expect(api.getJob).toHaveBeenCalledTimes(1); // never re-armed
  });

  it("does nothing when disabled", async () => {
    vi.mocked(api.getJob).mockClear();
    renderHook(false);
    await act(async () => {
      vi.advanceTimersByTime(10_000);
    });
    expect(api.getJob).not.toHaveBeenCalled();
  });
});
