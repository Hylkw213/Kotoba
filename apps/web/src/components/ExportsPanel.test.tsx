import { describe, expect, it } from "vitest";
import { cancelledStageLabel, speedLabel, stageLabel } from "./ExportsPanel";
import type { JobSnapshot } from "../player/useJobProgress";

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

describe("speedLabel", () => {
  it("omits the badge for 1.0x -- every export now runs at 1.0x, so it'd be on every row", () => {
    expect(speedLabel(1.0)).toBeNull();
  });

  it("omits the badge when speed is unknown", () => {
    expect(speedLabel(null)).toBeNull();
  });

  it("still shows a badge for an older job's non-1.0x recorded speed", () => {
    expect(speedLabel(1.5)).toBe("1.5×");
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
