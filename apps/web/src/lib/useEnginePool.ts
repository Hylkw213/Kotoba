import { useEffect, useState } from "react";
import * as api from "../api/client";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import type { EnginePool } from "../api/types";

/** The automatic engine pool's live state: one `GET /api/engines/pool`,
 * then the global SSE stream's `engines.pool` events. `null` until the
 * first answer (or when the api is too old to have the endpoint). */
export function useEnginePool(): EnginePool | null {
  const [pool, setPool] = useState<EnginePool | null>(null);
  useEffect(() => {
    let cancelled = false;
    api
      .getEnginePool()
      .then((p) => {
        if (!cancelled) setPool((cur) => cur ?? p);
      })
      .catch(() => undefined);
    const sub = subscribeToEvents(globalEventsUrl(), {
      "engines.pool": (p: EnginePool) => setPool(p),
    });
    return () => {
      cancelled = true;
      sub.close();
    };
  }, []);
  return pool;
}
