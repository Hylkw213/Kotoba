/** Types for `GET /api/docs/{id}/exports` and `DELETE /api/exports/{id}`
 * (the "past exports" list — see `apps/api/app/routers/exports.py`'s
 * `ExportListItem`/`list_exports`/`delete_export`). Kept out of
 * `api/types.ts` (owned by another agent this session) — the fetch
 * wrappers themselves are appended to `api/client.ts` and import these
 * types from here.
 */

import type { ExportFormat } from "./types";

/** Snapshot of a job's current progress during export. */
export interface ProgressSnapshot {
  stage?: string;
  /** The stage that was active right before a terminal `"cancelled"`/
   * `"failed"` `stage` was entered (e.g. `"synthesizing"`, `"decoding"`,
   * `"encoding"`) -- `null`/`undefined` while the job hasn't hit a
   * terminal stage, and on older rows persisted before this field existed.
   * Mirrors `ProgressTracker.interrupted_stage` in
   * `services/progress.py`; see `ExportsPanel.cancelledStageLabel`. */
  interrupted_stage?: string | null;
  fraction?: number; // 0-1
  done?: number;
  total?: number;
  unit?: string;
  rate?: number;
  rate_label?: string;
  eta_s?: number;
  elapsed_s?: number;
  message?: string;
}

/** Response hint from `POST /api/docs/{id}/exports`: how much of the job
 * was already cached from a prior run at the same settings. */
export interface ResumedFrom {
  done: number;
  total: number;
}

/** Mirrors `ExportListItem` in `apps/api/app/routers/exports.py`. `missing`
 * is a `done` job whose result file was since deleted from disk — the
 * download link is meaningless then, but the row is still worth showing. */
export type ExportListStatus = "pending" | "running" | "done" | "failed" | "cancelled" | "missing" | "delivered";

export interface ExportListItem {
  job_id: string;
  status: ExportListStatus;
  progress: number;
  message: string | null;
  format: ExportFormat | null;
  engine_id: string | null;
  voice_id: string | null;
  speed: number | null;
  include_skippable: boolean;
  /** Selected chapters and their name ("Chapters 3-4"); null = whole book. */
  chapter_ids?: string[] | null;
  chapters_label?: string | null;
  /** Which part was in which voice (`MixedVoices.mix_id`); null = one voice. */
  mix_id?: string | null;
  /** The book reads something else by now (its text, title, language,
   * voice, or what is skipped): not the file a new export would make. */
  outdated?: boolean;
  size_bytes: number | null;
  filename: string | null;
  created_at: string;
  finished_at: string | null;
  download_url: string | null;
  progress_snapshot: ProgressSnapshot | null;
  /** Set once the phone has the file (audio-retention plan); the PC copy
   * may then be gone (`file_present: false`). Either this + `file_present`
   * or `status: "delivered"` marks a delivered export. */
  delivered_at?: string | null;
  file_present?: boolean;
  /** With `missing`: the file is on a drive that isn't connected. */
  away?: boolean;
}
