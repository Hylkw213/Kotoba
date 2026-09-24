import { describe, expect, it } from "vitest";
import { findMatchingExport } from "./ExportDialog";
import type { ExportListItem, ExportListStatus } from "../api/exports";

function item(overrides: Partial<ExportListItem> = {}): ExportListItem {
  return {
    job_id: "job-1",
    status: "done",
    progress: 100,
    message: null,
    format: "m4b",
    engine_id: "kokoro",
    voice_id: "heart",
    speed: 1.0,
    include_skippable: false,
    size_bytes: 1024,
    filename: "book.m4b",
    created_at: new Date().toISOString(),
    finished_at: new Date().toISOString(),
    download_url: "/api/exports/job-1/download",
    progress_snapshot: null,
    ...overrides,
  };
}

const SETTINGS = { format: "m4b" as const, includeSkippable: false, engineId: "kokoro", voiceId: "heart" };

describe("findMatchingExport", () => {
  it("finds a done export matching format/skippable/engine/voice", () => {
    const done = item({ status: "done" });
    expect(findMatchingExport([done], SETTINGS)).toBe(done);
  });

  it("ignores an export with a different format", () => {
    const mp3 = item({ status: "done", format: "mp3" });
    expect(findMatchingExport([mp3], SETTINGS)).toBeNull();
  });

  it("ignores an export with different include_skippable", () => {
    const withCaptions = item({ status: "done", include_skippable: true });
    expect(findMatchingExport([withCaptions], SETTINGS)).toBeNull();
  });

  it("ignores an export at a different engine/voice", () => {
    const otherVoice = item({ status: "done", voice_id: "other" });
    expect(findMatchingExport([otherVoice], SETTINGS)).toBeNull();
  });

  it("ignores failed and missing exports -- those don't block starting a fresh one", () => {
    const failed = item({ status: "failed" as ExportListStatus, download_url: null });
    const missing = item({ status: "missing" as ExportListStatus });
    expect(findMatchingExport([failed], SETTINGS)).toBeNull();
    expect(findMatchingExport([missing], SETTINGS)).toBeNull();
  });

  it("matches a running, pending, or cancelled export too", () => {
    expect(findMatchingExport([item({ status: "running", download_url: null })], SETTINGS)?.status).toBe("running");
    expect(findMatchingExport([item({ status: "pending", download_url: null })], SETTINGS)?.status).toBe("pending");
    expect(findMatchingExport([item({ status: "cancelled", download_url: null })], SETTINGS)?.status).toBe(
      "cancelled",
    );
  });

  it("prefers a done match over a running/cancelled one for the same settings", () => {
    const cancelled = item({ job_id: "job-1", status: "cancelled", download_url: null });
    const done = item({ job_id: "job-2", status: "done" });
    expect(findMatchingExport([cancelled, done], SETTINGS)).toBe(done);
    expect(findMatchingExport([done, cancelled], SETTINGS)).toBe(done);
  });

  it("returns null when there is nothing matching", () => {
    expect(findMatchingExport([], SETTINGS)).toBeNull();
  });
});
