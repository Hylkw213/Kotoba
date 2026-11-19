import { useEffect, useState } from "react";
import * as api from "../api/client";
import { docEventsUrl, subscribeToEvents } from "../api/sse";
import type { ExportProgressEvent } from "../api/types";
import type { ProgressSnapshot } from "../api/exports";

/** Snapshot of a job's current progress, including stage, counts, rate, and ETA. */
export type JobSnapshot = ProgressSnapshot & {
  fraction: number; // 0-1 (required)
};

/** Builds a `JobSnapshot` from an `export.progress` SSE event. The backend
 * actually publishes the tracker's `snapshot()` fields FLAT on the event
 * object -- `{"job_id": ..., "progress": ..., "message": ..., **snapshot}`
 * (see `_publish_tracker` in `services/export.py`) -- not nested under a
 * `snapshot` key the way `ExportProgressEvent`'s declared type in
 * `api/types.ts` suggests, so `evt.snapshot` is always `undefined` on the
 * wire today (confirmed live: every field but `fraction`/`message` was
 * silently dropped, which is why the rate/ETA/stage never showed). Read
 * both -- preferring a genuinely nested `snapshot` should a future backend
 * version actually send one -- falling back to the flat fields that are
 * what's really on the wire now. */
function snapshotFromProgressEvent(evt: ExportProgressEvent): JobSnapshot {
  const flat = evt as unknown as ProgressSnapshot;
  const raw: ProgressSnapshot = evt.snapshot ?? flat;
  return {
    ...raw,
    fraction: raw.fraction ?? evt.progress / 100,
    message: raw.message ?? evt.message,
  };
}

/**
 * Hook that tracks an export job's progress via SSE with 2s polling fallback.
 * Subscribes to `export.progress` events on the document's SSE topic; if no
 * events arrive within 2 seconds, polls `GET /api/jobs/{id}` to refresh.
 * Returns the current progress snapshot, or null if not yet loaded.
 *
 * `initial` seeds the very first render (e.g. from the `progress_snapshot`
 * a `GET /api/docs/{id}/exports` row already carried, which itself reflects
 * a resumed job's `resumed_from` done/total) so the bar doesn't render
 * empty/zero for the ~2s until the first SSE tick or poll lands.
 */
export function useJobProgress(
  docId: string,
  jobId: string,
  initial?: JobSnapshot | null,
  /** When false, no SSE subscription or polling happens (e.g. for a finished
   * export, whose progress is never shown). Defaults to true. */
  enabled = true,
): JobSnapshot | null {
  const [snapshot, setSnapshot] = useState<JobSnapshot | null>(initial ?? null);

  useEffect(() => {
    if (!enabled) return;
    // Set by cleanup so an in-flight poll (already past its timer, awaiting
    // `getJob`) can't setState on an unmounted component or re-arm forever.
    let cancelled = false;
    // Timer to trigger polling if SSE events don't arrive
    let pollTimer: ReturnType<typeof setTimeout> | null = null;

    function resetPollTimer() {
      if (cancelled) return;
      if (pollTimer) clearTimeout(pollTimer);
      pollTimer = setTimeout(async () => {
        try {
          // Try to fetch the job's current state as a fallback if SSE is silent
          const job = await api.getJob(jobId);
          if (cancelled) return;
          // Convert Job's progress (0-100) to snapshot's fraction (0-1).
          // `/api/jobs/{id}` only carries the legacy flat progress/message
          // pair, not a rich snapshot -- merge onto whatever richer state
          // (stage/rate/eta) an earlier SSE tick already established
          // instead of clobbering it, so a single missed tick doesn't
          // blank out the rate/ETA display.
          setSnapshot((prev) => ({
            ...prev,
            fraction: Math.min(Math.max(job.progress / 100, 0), 1),
            message: job.message ?? prev?.message,
          }));
        } catch (err) {
          // Polling failed, but SSE might still work or the job might be done
          // Keep the existing snapshot and try again on the next cycle
        }
        if (cancelled) return;
        resetPollTimer(); // Schedule the next poll
      }, 2000);
    }

    // Subscribe to SSE events on this doc's topic
    const sub = subscribeToEvents(docEventsUrl(docId), {
      "export.progress": (evt: ExportProgressEvent) => {
        if (evt.job_id !== jobId) return; // Ignore events for other jobs
        // Reset the polling timer whenever we get an SSE event
        resetPollTimer();
        setSnapshot(snapshotFromProgressEvent(evt));
      },
    });

    // Start polling immediately in case SSE doesn't work or is slow to connect
    resetPollTimer();

    return () => {
      cancelled = true;
      if (pollTimer) clearTimeout(pollTimer);
      sub.close();
    };
  }, [docId, jobId, enabled]);

  return snapshot;
}
