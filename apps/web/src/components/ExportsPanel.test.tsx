import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api/client";

import { ExportsPanel, cancelledStageLabel, playbackSpeedLabel, stageLabel } from "./ExportsPanel";
import type { JobSnapshot } from "../player/useJobProgress";

vi.mock("../api/client", () => ({ listExports: vi.fn(), cancelExport: vi.fn(), createExport: vi.fn(), deleteExport: vi.fn(), docCoverUrl: (id: string) => `/cover/${id}` }));
vi.mock("../api/sse", () => ({
  docEventsUrl: () => "",
  globalEventsUrl: () => "",
  subscribeToEvents: () => ({ close: () => undefined }),
}));

function snapshot(overrides: Partial<JobSnapshot> = {}): JobSnapshot {
  return { fraction: 0, ...overrides };
}

describe("stageLabel", () => {
  it('maps stage "pending" to "Starting…" instead of falling back to "Processing"', () => {
    expect(stageLabel(snapshot({ stage: "pending" }), null)).toBe("Starting…");
  });

  it('stays "Starting…" for "pending" even when done/total are already populated', () => {
    // The tracker's total is known (len(included) chunks) before the stage
    // even switches to "synthesizing" -- a stray done/total on a still-
    // "pending" snapshot must not produce a misleading "X / X chunks".
    expect(stageLabel(snapshot({ stage: "pending", done: 771, total: 771, unit: "chunks" }), null)).toBe(
      "Starting…",
    );
  });

  it('prefers a "pending" snapshot\'s own message when present', () => {
    expect(stageLabel(snapshot({ stage: "pending", message: "queued" }), null)).toBe("queued");
  });

  it("says why it waits", () => {
    const waiting = { stage: "waiting", message: "Waiting for another app", done: 3, total: 12 };
    expect(stageLabel(snapshot(waiting), null)).toBe("Waiting for another app");
  });

  it('shows "Synthesized (cached)" when synthesizing is instantly done === total (fully-cached resume)', () => {
    expect(
      stageLabel(snapshot({ stage: "synthesizing", done: 771, total: 771, unit: "chunks" }), null),
    ).toBe("Synthesized (cached)");
  });

  it("still shows the normal N / M synthesizing label when done < total", () => {
    expect(stageLabel(snapshot({ stage: "synthesizing", done: 3, total: 12, unit: "chunks" }), null)).toBe(
      "Synthesizing: 3 / 12 chunks",
    );
  });

  it("renders decoding/encoding stages as before", () => {
    expect(stageLabel(snapshot({ stage: "decoding", done: 121, total: 771, unit: "chunks" }), null)).toBe(
      "Decoding: 121 / 771 chunks",
    );
    expect(stageLabel(snapshot({ stage: "encoding", done: 40, total: 99, unit: "s" }), "mp3")).toBe(
      "Encoding MP3: 40 / 99 s",
    );
  });

  it("falls back to a generic title for an unrecognized stage with no message", () => {
    expect(stageLabel(snapshot({ stage: "" }), null)).toBe("Processing");
  });
});

describe("playbackSpeedLabel", () => {
  it("omits the badge for 1.0x -- every export now runs at 1.0x, so it'd be on every row", () => {
    expect(playbackSpeedLabel(1.0)).toBeNull();
  });

  it("omits the badge when speed is unknown", () => {
    expect(playbackSpeedLabel(null)).toBeNull();
  });

  it("still shows a badge for an older job's non-1.0x recorded speed", () => {
    expect(playbackSpeedLabel(1.5)).toBe("1.5×");
  });
});

describe("cancelledStageLabel", () => {
  it("reads decoding's own stage-relative fraction, not the legacy composite percentage", () => {
    // The exact repro: decoding 121/771 chunks (16% of the decode stage)
    // published a legacy composite progress of 86 (capped by
    // _DECODE_PROGRESS_MAX in services/export.py) -- the label must use the
    // snapshot's fraction for the percentage, and the legacy number only to
    // pick the stage bucket (85 < 86 <= 92 -> decoding), never render 86
    // itself.
    expect(cancelledStageLabel({ fraction: 0.157 }, 86)).toBe("Cancelled while decoding (16%)");
  });

  it("labels a cancel mid-synthesis and mid-encoding the same way", () => {
    // legacyProgress values consistent with `_legacy_progress_number`'s
    // per-stage formula (round(fraction * 85) for synthesizing,
    // round(92 + fraction * 7) for encoding) -- the exact value only needs
    // to land in the right bucket, not match `fraction` numerically (the
    // two numbers measure different things: legacyProgress is the whole-
    // job composite, fraction is stage-relative).
    expect(cancelledStageLabel({ fraction: 0.62 }, 53)).toBe("Cancelled while synthesizing (62%)");
    expect(cancelledStageLabel({ fraction: 0.4 }, 96)).toBe("Cancelled while encoding (40%)");
  });

  it("picks the stage from the legacy composite number, never from progress_snapshot.stage", () => {
    // This is what the job row's persisted `progress_snapshot` actually
    // looks like by the time a reader fetches it back (confirmed live):
    // `run_export`'s CancelledError handler already overwrote `stage` to
    // "cancelled" before publishing, even though `done`/`total`/`fraction`
    // are still the real numbers from the interrupted stage. The function
    // doesn't even accept a `stage` field -- this only exercises that
    // `fraction` alone is enough.
    expect(cancelledStageLabel({ fraction: 0.157 }, 86)).toBe("Cancelled while decoding (16%)");
  });

  it("falls back to the legacy composite percentage when no snapshot is available at all", () => {
    expect(cancelledStageLabel(null, 86)).toBe("Cancelled at 86%");
    expect(cancelledStageLabel(undefined, 86)).toBe("Cancelled at 86%");
  });

  it("falls back when the snapshot has no fraction", () => {
    expect(cancelledStageLabel({ fraction: undefined }, 86)).toBe("Cancelled at 86%");
  });

  it("buckets exactly at the synth/decode/encode boundaries (no interrupted_stage on the snapshot)", () => {
    expect(cancelledStageLabel({ fraction: 1 }, 85)).toBe("Cancelled while synthesizing (100%)");
    expect(cancelledStageLabel({ fraction: 0 }, 85.1)).toBe("Cancelled while decoding (0%)");
    expect(cancelledStageLabel({ fraction: 1 }, 92)).toBe("Cancelled while decoding (100%)");
    expect(cancelledStageLabel({ fraction: 0 }, 92.1)).toBe("Cancelled while encoding (0%)");
  });

  it("prefers snapshot.interrupted_stage over the legacy-progress bucket heuristic", () => {
    // legacyProgress of 53 would bucket to "synthesizing" via
    // `stageFromLegacyProgress`, but an explicit `interrupted_stage` wins
    // regardless of what the legacy number says.
    expect(cancelledStageLabel({ fraction: 0.16, interrupted_stage: "decoding" }, 53)).toBe(
      "Cancelled while decoding (16%)",
    );
    expect(cancelledStageLabel({ fraction: 0.4, interrupted_stage: "encoding" }, 10)).toBe(
      "Cancelled while encoding (40%)",
    );
  });

  it("falls back to the legacy-progress bucket heuristic when interrupted_stage is missing (older rows)", () => {
    expect(cancelledStageLabel({ fraction: 0.157, interrupted_stage: null }, 86)).toBe(
      "Cancelled while decoding (16%)",
    );
    expect(cancelledStageLabel({ fraction: 0.157 }, 86)).toBe("Cancelled while decoding (16%)");
  });
});

describe("ExportsPanel Send to phone", () => {
  let root: Root;
  let container: HTMLDivElement;
  const sendToPhone = vi.fn(async () => ({ queued: true as const }));
  const doneItem = {
    job_id: "job-1", status: "done", progress: 100, message: null, format: "mp3",
    engine_id: "kokoro", voice_id: "v", speed: 1, include_skippable: false,
    size_bytes: 1000, filename: "a.mp3", created_at: new Date().toISOString(),
    finished_at: null, download_url: "/dl/1", progress_snapshot: null,
  };
  const phone = (id: string, name: string, connected: boolean) => ({
    id, name, connected, lastSeenAt: null, lastIp: null, pairedAt: 1,
  });
  const flush = () => act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  const sendBtn = () =>
    [...container.querySelectorAll("button")].find((b) => b.textContent === "Send to phone") ?? null;

  function install(devices: ReturnType<typeof phone>[] | null) {
    if (devices === null) {
      delete (window as unknown as { kotobaDesktop?: unknown }).kotobaDesktop;
      return;
    }
    (window as unknown as { kotobaDesktop: unknown }).kotobaDesktop = {
      phone: {
        status: async () => ({ devices, searching: false }),
        onStatus: () => () => undefined,
        sendToPhone,
      },
    };
  }

  async function mount() {
    await act(async () => root.render(<ExportsPanel docId="d" />));
    await flush();
  }

  beforeEach(() => {
    sendToPhone.mockClear();
    vi.mocked(api.listExports).mockResolvedValue([doneItem] as never);
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    delete (window as unknown as { kotobaDesktop?: unknown }).kotobaDesktop;
  });

  it("says what a waiting export waits for, and cancels it", async () => {
    install(null);
    const waiting = { ...doneItem, status: "pending", message: "hdd isn't connected.", download_url: null };
    vi.mocked(api.listExports).mockResolvedValue([waiting] as never);
    const cancel = vi.spyOn(api, "cancelExport").mockResolvedValue(undefined as never);
    await mount();
    expect(container.textContent).toContain("hdd isn't connected.");
    await act(async () => [...container.querySelectorAll("button")].find((b) => b.textContent === "Cancel")!.click());
    expect(cancel).toHaveBeenCalledWith("job-1");
  });

  it("is hidden without a bridge or without paired phones", async () => {
    install(null);
    await mount();
    expect(container.querySelector('a[aria-label="Download"]')).not.toBeNull();
    expect(sendBtn()).toBeNull();
    act(() => root.unmount());
    root = createRoot(container);
    install([]);
    await mount();
    expect(sendBtn()).toBeNull();
  });

  it("sends and reports Sent when the phone is connected", async () => {
    install([phone("p1", "Pixel", true)]);
    await mount();
    await act(async () => sendBtn()!.click());
    expect(sendToPhone).toHaveBeenCalledWith("p1", "job-1");
    expect(container.textContent).toContain("Sent to Pixel");
  });

  it("reports Queued when the phone is not connected", async () => {
    install([phone("p1", "Pixel", false)]);
    await mount();
    await act(async () => sendBtn()!.click());
    expect(container.textContent).toContain("Queued — it'll arrive when Pixel connects");
  });

  it("offers a menu with several phones", async () => {
    install([phone("p1", "Pixel", true), phone("p2", "Galaxy", false)]);
    await mount();
    await act(async () => sendBtn()!.click());
    expect(sendToPhone).not.toHaveBeenCalled();
    const item = [...container.querySelectorAll('[role="menuitem"]')].find((b) => b.textContent === "Galaxy")!;
    await act(async () => (item as HTMLElement).click());
    expect(sendToPhone).toHaveBeenCalledWith("p2", "job-1");
    expect(container.textContent).toContain("Queued");
  });
});

describe("ExportsPanel delivered export", () => {
  let root: Root;
  let container: HTMLDivElement;
  const base = {
    job_id: "job-9", status: "done", progress: 100, message: null, format: "m4b",
    engine_id: "kokoro", voice_id: "v", speed: 1, include_skippable: false,
    size_bytes: 1000, filename: "a.m4b", created_at: new Date().toISOString(),
    finished_at: null, download_url: "/dl/9", progress_snapshot: null,
  };
  beforeEach(() => {
    container = document.createElement("div");
    document.body.appendChild(container);
    root = createRoot(container);
    (window as unknown as { kotobaDesktop: unknown }).kotobaDesktop = {
      phone: {
        status: async () => ({ devices: [{ id: "p", name: "Pixel", connected: true, lastSeenAt: null, lastIp: null, pairedAt: 1 }], searching: false }),
        onStatus: () => () => undefined,
        sendToPhone: vi.fn(),
      },
    };
  });
  afterEach(() => {
    act(() => root.unmount());
    container.remove();
    delete (window as unknown as { kotobaDesktop?: unknown }).kotobaDesktop;
  });

  async function mountWith(item: object) {
    vi.mocked(api.listExports).mockResolvedValue([item] as never);
    await act(async () => root.render(<ExportsPanel docId="d" />));
    await act(async () => { await new Promise((r) => setTimeout(r, 0)); });
  }

  it.each([
    ["status delivered", { ...base, status: "delivered", download_url: null }],
    ["delivered_at + file_present false", { ...base, delivered_at: "2026-11-12T10:00:00Z", file_present: false }],
  ])("shows the phone note and hides actions (%s)", async (_n, item) => {
    await mountWith(item);
    expect(container.textContent).toContain("On your phone · removed from this computer");
    expect(container.textContent).not.toContain("Download");
    expect(container.textContent).not.toContain("Send to phone");
  });

  it("keeps Download for a delivered export whose file is still present", async () => {
    await mountWith({ ...base, delivered_at: "2026-11-12T10:00:00Z", file_present: true });
    expect(container.textContent).not.toContain("On your phone");
    expect(container.querySelector('a[aria-label="Download"]')).not.toBeNull();
  });

  it.each(["cancelled", "failed"])("a %s export that is started again is replaced, not kept beside the new one", async (status) => {
    vi.mocked(api.createExport).mockReset().mockResolvedValue({ job_id: "job-10", resumed_from: null });
    vi.mocked(api.deleteExport).mockReset().mockResolvedValue(undefined);
    await mountWith({ ...base, status, download_url: null });
    const again = () => container.querySelector<HTMLButtonElement>(".exports-item-retry")!;
    await act(async () => again().click());
    expect(api.createExport).toHaveBeenCalledOnce();
    expect(vi.mocked(api.deleteExport).mock.calls).toEqual([["job-9"]]);

    vi.mocked(api.createExport).mockRejectedValue(new Error("gone"));
    await act(async () => again().click());
    expect(api.deleteExport).toHaveBeenCalledOnce(); // not started: the old one stays
  });

  it("asks before cancelling a running export (inline confirm, shows progress)", async () => {
    vi.mocked(api.cancelExport).mockResolvedValue(undefined as never);
    await mountWith({
      ...base, status: "running", download_url: null, progress: 40,
      progress_snapshot: { stage: "synthesizing", fraction: 0.46, done: 2537, total: 5510, unit: "chunks" },
    });
    const stop = container.querySelector('button[aria-label^="Cancel"], button.export-progress-cancel, .exports-item-progress button') as HTMLButtonElement;
    expect(stop).toBeTruthy();
    await act(async () => stop.click());
    expect(api.cancelExport).not.toHaveBeenCalled();
    expect(container.textContent).toContain("Stop the export?");
    expect(container.textContent).toContain("2,537 of 5,510 parts done");
    const keep = [...container.querySelectorAll("button")].find((b) => b.textContent === "Keep going")!;
    await act(async () => keep.click());
    expect(container.textContent).not.toContain("Stop the export?");
    expect(api.cancelExport).not.toHaveBeenCalled();
    await act(async () => (container.querySelector(".exports-item-progress button") as HTMLButtonElement).click());
    const yes = [...container.querySelectorAll("button")].find((b) => b.textContent === "Stop export")!;
    await act(async () => yes.click());
    expect(api.cancelExport).toHaveBeenCalledWith("job-9");
  });
});
