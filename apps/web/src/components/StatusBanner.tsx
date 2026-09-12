import type { Engine } from "../api/types";

/** Engine availability strip, seeded from `GET /api/engines` and kept live
 * by the global SSE stream's `engine.status` events (see `App.tsx`).
 * Shows load/download progress (`progress.stage`/`pct`) while an engine is
 * loading, and surfaces "unreachable" engines with their error. */
export function StatusBanner({ engines }: { engines: Engine[] }) {
  if (engines.length === 0) return null;
  return (
    <div className="status-banner" role="status">
      {engines.map((e) => (
        <span className="engine" key={e.id} title={e.error ?? undefined}>
          <span className={`status-dot ${e.availability}`} />
          {e.display_name}
          {e.availability === "loading" && e.progress && (
            <span className="engine-progress">
              {" — "}
              {e.progress.stage}
              {e.progress.pct != null ? ` ${e.progress.pct.toFixed(0)}%` : "…"}
            </span>
          )}
          {e.availability === "unreachable" && <span className="engine-error"> — unreachable</span>}
          {e.availability === "error" && e.error && <span className="engine-error"> — {e.error}</span>}
        </span>
      ))}
    </div>
  );
}
