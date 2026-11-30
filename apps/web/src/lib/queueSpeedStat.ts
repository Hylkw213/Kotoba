/** Persists which speed stat the Queue banner shows (`localStorage`, off by
 * default). Same pattern as `screenOverlay.ts`: a tiny subscribe so the
 * Settings select and `QueueTab` see changes without a reload. */

export type QueueSpeedStat = "off" | "audio" | "realtime" | "parts";

export const QUEUE_SPEED_STAT_OPTIONS: { value: QueueSpeedStat; label: string }[] = [
  { value: "off", label: "Off" },
  { value: "audio", label: "Audio per minute" },
  { value: "realtime", label: "× real time" },
  { value: "parts", label: "Parts per minute" },
];

const KEY = "queue.speedStat";

const listeners = new Set<() => void>();

function isStat(v: unknown): v is QueueSpeedStat {
  return QUEUE_SPEED_STAT_OPTIONS.some((o) => o.value === v);
}

export function loadQueueSpeedStat(): QueueSpeedStat {
  try {
    const v = window.localStorage.getItem(KEY);
    return isStat(v) ? v : "off";
  } catch {
    return "off";
  }
}

export function storeQueueSpeedStat(v: QueueSpeedStat): void {
  try {
    window.localStorage.setItem(KEY, v);
  } catch {
    // ignore -- the in-memory notify below still applies for this session
  }
  for (const l of listeners) l();
}

/** `useSyncExternalStore`-shaped subscribe. */
export function subscribeQueueSpeedStat(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}
