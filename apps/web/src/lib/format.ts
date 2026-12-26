/** Sizes, durations and clocks, written the same way on every screen. */

const SIZE_UNITS = ["KB", "MB", "GB", "TB"];

/** A file or download size in decimal units, as file managers show them:
 * "512 B", "1.5 KB", "300 MB", "2.5 GB". */
export function formatBytes(bytes: number): string {
  if (!(bytes >= 1000)) return `${Math.max(0, Math.round(bytes || 0))} B`;
  let v = bytes / 1000;
  let i = 0;
  while (v >= 999.5 && i < SIZE_UNITS.length - 1) {
    v /= 1000;
    i++;
  }
  return `${v.toFixed(v < 9.95 ? 1 : 0)} ${SIZE_UNITS[i]}`;
}

/** Memory (RAM or video memory) the api counts in MiB: "3.7 GB". */
export function formatMemory(mb: number): string {
  return `${(mb / 1024).toFixed(1)} GB`;
}

/** A length of time: "0 min", "<1 min", "42 min", "1 h", "2 h 5 min". */
export function formatDuration(seconds: number): string {
  if (!(seconds > 0)) return "0 min";
  if (seconds < 60) return "<1 min";
  const totalMin = Math.round(seconds / 60);
  if (totalMin < 60) return `${totalMin} min`;
  const h = Math.floor(totalMin / 60);
  const m = totalMin % 60;
  return m === 0 ? `${h} h` : `${h} h ${m} min`;
}

/** Time still to go: "less than a minute left", "1 h 5 min left"; null
 * when it isn't known. */
export function formatTimeLeft(seconds: number | null | undefined): string | null {
  if (seconds == null || !Number.isFinite(seconds) || seconds < 0) return null;
  if (seconds < 30) return "less than a minute left";
  return `${formatDuration(Math.max(seconds, 60))} left`;
}

/** A player clock: "1:05", "1:02:05"; "--:--" when unknown. */
export function formatClock(totalSeconds: number): string {
  if (!Number.isFinite(totalSeconds) || totalSeconds < 0) return "--:--";
  const total = Math.floor(totalSeconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const ss = String(total % 60).padStart(2, "0");
  return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}
