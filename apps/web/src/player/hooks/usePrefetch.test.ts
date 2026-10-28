import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../../api/client";
import { useAudioStore } from "../../store/audio";
import { useReaderStore } from "../../store/reader";
import {
  cancelChunkDurationsRefresh,
  DURATIONS_REFRESH_DEBOUNCE_MS,
  scheduleChunkDurationsRefresh,
} from "./usePrefetch";

const doc = (id: string) => ({ id, engine_id: "kokoro", voice_id: "v" }) as never;

describe("chunk durations refresh", () => {
  let spy: ReturnType<typeof vi.spyOn>;

  beforeEach(() => {
    vi.useFakeTimers();
    spy = vi.spyOn(api, "getChunkDurations");
    useReaderStore.setState({ currentDoc: doc("d1") });
    useAudioStore.getState().setChunkDurations(null);
  });
  afterEach(() => {
    cancelChunkDurationsRefresh();
    spy.mockRestore();
    vi.useRealTimers();
    useReaderStore.setState({ currentDoc: null });
    useAudioStore.getState().reset();
  });

  it("refetches once after the debounce", async () => {
    spy.mockResolvedValue({ durations: [1, null] } as never);
    scheduleChunkDurationsRefresh(doc("d1"));
    expect(spy).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(DURATIONS_REFRESH_DEBOUNCE_MS);
    expect(spy).toHaveBeenCalledTimes(1);
    expect(useAudioStore.getState().chunkDurationsS).toEqual([1, null]);
  });

  it("collapses a burst of events into one request", async () => {
    spy.mockResolvedValue({ durations: [1] } as never);
    for (let i = 0; i < 5; i++) {
      scheduleChunkDurationsRefresh(doc("d1"));
      await vi.advanceTimersByTimeAsync(100);
    }
    await vi.advanceTimersByTimeAsync(DURATIONS_REFRESH_DEBOUNCE_MS);
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it("ignores a response for a document that is no longer current", async () => {
    let resolve!: (v: unknown) => void;
    spy.mockReturnValue(new Promise((r) => (resolve = r)) as never);
    scheduleChunkDurationsRefresh(doc("d1"));
    await vi.advanceTimersByTimeAsync(DURATIONS_REFRESH_DEBOUNCE_MS);
    useReaderStore.setState({ currentDoc: doc("d2") });
    resolve({ durations: [9] });
    await vi.advanceTimersByTimeAsync(0);
    expect(useAudioStore.getState().chunkDurationsS).toBeNull();
  });

  it("an older in-flight response cannot clobber a newer one", async () => {
    const resolvers: ((v: unknown) => void)[] = [];
    spy.mockImplementation((() => new Promise((r) => resolvers.push(r))) as never);
    scheduleChunkDurationsRefresh(doc("d1"));
    await vi.advanceTimersByTimeAsync(DURATIONS_REFRESH_DEBOUNCE_MS);
    scheduleChunkDurationsRefresh(doc("d1"));
    await vi.advanceTimersByTimeAsync(DURATIONS_REFRESH_DEBOUNCE_MS);
    resolvers[1]({ durations: [2] });
    await vi.advanceTimersByTimeAsync(0);
    resolvers[0]({ durations: [1, 1] });
    await vi.advanceTimersByTimeAsync(0);
    expect(useAudioStore.getState().chunkDurationsS).toEqual([2]);
  });
});
