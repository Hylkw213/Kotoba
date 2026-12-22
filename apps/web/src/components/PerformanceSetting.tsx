import { useEffect, useState } from "react";
import * as api from "../api/client";
import type { Engine, GpuStatus } from "../api/types";
import { getDesktopBridge } from "../lib/desktop";
import {
  QUEUE_SPEED_STAT_OPTIONS,
  type QueueSpeedStat,
  loadQueueSpeedStat,
  storeQueueSpeedStat,
} from "../lib/queueSpeedStat";
import { useEnginePool } from "../lib/useEnginePool";
import type { SettingsSaver } from "../lib/useSettingsSaver";
import { useReaderStore } from "../store/reader";
import { ComputeDeviceSetting } from "./ComputeDeviceSetting";
import { MAX_ENGINES, parseParallel, poolStatusLine } from "./enginePool";
import { NumberField, SettingItem, SettingsGroup, Switch } from "./settingsUi";

// How often the video memory meter polls `GET /api/gpu` while it is shown.
const GPU_POLL_INTERVAL_MS = 3000;

/** "3.7 GB" for the video memory meter. */
function formatGb(mb: number): string {
  return `${(mb / 1024).toFixed(1)} GB`;
}

/** MB as GB for the "keep free" field, to two decimals (4096 -> 4). */
function mbToGb(mb: number): number {
  return Math.round((mb / 1024) * 100) / 100;
}

/** Who is using the video memory now, and the part Kotoba leaves free. */
function VideoMemoryMeter({ gpu, totalMb, engines }: { gpu: GpuStatus; totalMb: number; engines: Engine[] }) {
  const usedMb = gpu.used_mb ?? 0;
  const othersMb = gpu.others_mb ?? 0;
  const kotobaMb = Object.values(gpu.engines).reduce((a, b) => a + b, 0);
  const pct = (mb: number) => `${Math.min(100, Math.max(0, (mb / totalMb) * 100))}%`;
  const legend = [
    { kind: "engine", label: "Kotoba", mb: kotobaMb },
    { kind: "others", label: "Other apps", mb: othersMb },
    { kind: "reserve", label: "Kept free", mb: gpu.reserve_mb },
  ];
  return (
    <div className="settings-gpu-budget">
      <div className="settings-gpu-budget-head">
        <span>
          {formatGb(usedMb)} of {formatGb(totalMb)} in use
        </span>
        {gpu.pressure && <span className="settings-gpu-budget-pressure">Short on video memory</span>}
      </div>
      <div
        className="settings-gpu-budget-bar"
        role="img"
        aria-label={`${Math.round(usedMb)} of ${Math.round(totalMb)} MB video memory in use; ${Math.round(gpu.reserve_mb)} MB kept free`}
      >
        {Object.entries(gpu.engines).map(([id, mb]) => (
          <span
            key={id}
            className="settings-gpu-budget-seg settings-gpu-budget-seg-engine"
            style={{ width: pct(mb) }}
            title={`${engines.find((e) => e.id === id)?.display_name ?? id}: ${Math.round(mb)} MB`}
          />
        ))}
        {othersMb > 0 && (
          <span
            className="settings-gpu-budget-seg settings-gpu-budget-seg-others"
            style={{ width: pct(othersMb) }}
            title={`Other apps: ${Math.round(othersMb)} MB`}
          />
        )}
        <span
          className="settings-gpu-budget-reserve-marker"
          style={{ left: pct(totalMb - gpu.reserve_mb) }}
          title={`Kept free: ${gpu.reserve_mb} MB`}
        />
      </div>
      <ul className="settings-gpu-budget-legend">
        {legend.map(({ kind, label, mb }) => (
          <li key={kind}>
            <span className={`settings-gpu-swatch settings-gpu-swatch-${kind}`} aria-hidden="true" />
            {label} <span className="settings-gpu-budget-num">{formatGb(mb)}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

/** Settings > Performance: where the speech engine runs, how hard it works
 * on a book, and how much video memory it leaves alone. */
export function PerformanceSetting({ saver: { settings, save, errorFor } }: { saver: SettingsSaver }) {
  const engines = useReaderStore((s) => s.engines);
  const compute = getDesktopBridge()?.compute;
  const pool = useEnginePool();
  const [gpu, setGpu] = useState<GpuStatus | null>(null);
  const [parallelInvalid, setParallelInvalid] = useState(false);
  const [speedStat, setSpeedStat] = useState<QueueSpeedStat>(loadQueueSpeedStat);

  // A desktop platform that offers no GPU (Windows, ADR 0037) always runs
  // one engine on the CPU, so the GPU/video-memory controls do nothing there.
  const [cpuOnlyPlatform, setCpuOnlyPlatform] = useState(false);
  useEffect(() => {
    if (!compute) return;
    let cancelled = false;
    compute
      .get()
      .then((info) => {
        if (!cancelled) setCpuOnlyPlatform(!info.choices.some((c) => c === "cuda" || c === "rocm"));
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [compute]);

  useEffect(() => {
    let cancelled = false;
    async function poll(): Promise<void> {
      try {
        const status = await api.getGpuStatus();
        if (!cancelled) setGpu(status);
      } catch {
        // Keep the last known reading; the next tick retries.
      }
    }
    void poll();
    const id = window.setInterval(() => void poll(), GPU_POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(id);
    };
  }, []);

  // Less than the whole card: keeping it all free would prepare nothing.
  const reserveMaxGb = gpu?.total_mb ? Math.max(0, Math.floor(((gpu.total_mb - 1) / 1024) * 100) / 100) : 24;

  return (
    <>
      {compute && <ComputeDeviceSetting bridge={compute} />}

      <SettingsGroup title="Preparing books" id="settings-preparing-books">
        {cpuOnlyPlatform ? (
          <p className="settings-status" id="settings-cpu-only-note">
            On Windows, Kotoba prepares books with one engine on the CPU, so there is nothing to tune here yet.
          </p>
        ) : (
          <>
            <SettingItem
              label="Engines per book"
              description="Automatic adds engines while there's video memory and RAM to spare, so a book is ready sooner, and gives them back when another app needs it. Enter a number to always use exactly that many."
              htmlFor="settings-parallel-prepare"
              status={{ id: "settings-pool-status", text: poolStatusLine(pool) }}
              error={
                parallelInvalid
                  ? `Enter a whole number from 1 to ${MAX_ENGINES}, or leave it empty for automatic.`
                  : errorFor("parallel_prepare")
              }
            >
              <NumberField
                id="settings-parallel-prepare"
                value={settings.parallel_prepare ?? null}
                unit="engines"
                min={1}
                max={MAX_ENGINES}
                placeholder="Automatic"
                ariaLabel="Engines per book (empty for automatic)"
                describedBy="settings-pool-status"
                invalid={parallelInvalid}
                parse={(text) => {
                  const n = parseParallel(text);
                  setParallelInvalid(n === "invalid");
                  return n === "invalid" ? undefined : n;
                }}
                onCommit={(n) => save({ parallel_prepare: n })}
                onEdit={() => setParallelInvalid(false)}
              />
            </SettingItem>
            <SettingItem
              label="Learn how many engines fit"
              description="Gets back to the number that fitted before more quickly. Kotoba keeps only that number and how much video memory other apps used, never which apps. Turning this off deletes it."
              htmlFor="settings-learn-pool"
              error={errorFor("learn_pool_size")}
            >
              <Switch
                id="settings-learn-pool"
                checked={settings.learn_pool_size ?? true}
                onChange={(v) => save({ learn_pool_size: v })}
              />
            </SettingItem>
          </>
        )}
        <SettingItem
          label="Show speed"
          description="How fast a book is being prepared, on the Queue page."
          htmlFor="settings-queue-speed"
        >
          <select
            id="settings-queue-speed"
            value={speedStat}
            onChange={(e) => {
              const v = e.target.value as QueueSpeedStat;
              setSpeedStat(v);
              storeQueueSpeedStat(v);
            }}
          >
            {QUEUE_SPEED_STAT_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
        </SettingItem>
      </SettingsGroup>

      {!cpuOnlyPlatform && (
        <SettingsGroup title="Video memory">
          {gpu && !gpu.available ? (
            <p className="settings-gpu-budget-unavailable">
              Kotoba can't read video memory on this computer, so it doesn't hold back for other apps.
            </p>
          ) : (
            <>
              {gpu?.total_mb && <VideoMemoryMeter gpu={gpu} totalMb={gpu.total_mb} engines={engines} />}
              <SettingItem
                label="Video memory to keep free"
                description="Kotoba backs off when less than this is free, leaving room for other apps."
                htmlFor="settings-vram-reserve"
                error={
                  errorFor("vram_reserve_mb") ??
                  (gpu?.total_mb && settings.vram_reserve_mb >= gpu.total_mb
                    ? `More than this card has (${formatGb(gpu.total_mb)}): nothing can be prepared. Keep free less.`
                    : null)
                }
              >
                {/* In GB, like the meter above; saved in MB. */}
                <NumberField
                  id="settings-vram-reserve"
                  value={mbToGb(settings.vram_reserve_mb)}
                  unit="GB"
                  min={0}
                  max={reserveMaxGb}
                  step={0.25}
                  parse={(text) => {
                    const gb = Number(text.trim().replace(",", "."));
                    if (text.trim() === "" || !Number.isFinite(gb)) return undefined;
                    return Math.min(reserveMaxGb, Math.max(0, gb));
                  }}
                  onCommit={(gb) => save({ vram_reserve_mb: Math.round((gb ?? 0) * 1024) })}
                />
              </SettingItem>
            </>
          )}
        </SettingsGroup>
      )}
    </>
  );
}
