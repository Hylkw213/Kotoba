import type { EngineStatusEntry } from "../api/types";

/** Informational engine availability strip, fed by the global SSE stream's
 * `engine.status` events (see `App.tsx`). Purely informational in M2 — no
 * load/unload controls until engine selection lands (M5/M6).
 */
export function StatusBanner({ engines }: { engines: EngineStatusEntry[] }) {
  if (engines.length === 0) return null;
  return (
    <div className="status-banner" role="status">
      {engines.map((e) => (
        <span className="engine" key={e.id}>
          <span className={`status-dot ${e.availability}`} />
          {e.display_name}
        </span>
      ))}
    </div>
  );
}
