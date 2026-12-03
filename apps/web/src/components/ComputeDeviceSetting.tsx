import { useEffect, useState } from "react";
import type { ComputeBridge, ComputeChoice, ComputeInfo } from "../lib/desktop";

const LABELS: Record<ComputeChoice, string> = {
  auto: "Automatic",
  cuda: "NVIDIA GPU (CUDA)",
  rocm: "AMD GPU (ROCm)",
  cpu: "CPU",
};

const FLAVOR_NAMES: Record<string, string> = { cuda: "NVIDIA GPU (CUDA)", rocm: "AMD GPU (ROCm)", cpu: "CPU" };

// What "Automatic" means here. Windows offers no GPU choices (ADR 0037,
// CPU only), so it says that instead of describing a GPU order it never uses.
function platformNote(info: ComputeInfo): string {
  const gpus = info.choices.some((c) => c === "cuda" || c === "rocm");
  return gpus
    ? "Automatic uses an NVIDIA GPU if there is one, then an AMD GPU, then the CPU. A GPU choice downloads its own runtime (several GB) the first time."
    : "On Windows, Kotoba runs on the CPU for now: GPU support isn't there yet.";
}

function optionLabel(choice: ComputeChoice, info: ComputeInfo): string {
  if ((choice === "cuda" || choice === "rocm") && !info.hardware[choice]) return `${LABELS[choice]}, not found`;
  return LABELS[choice];
}

/** Desktop only: which device the speech engine runs on. The choice is
 * stored by the desktop shell and applies on the next start, so a change
 * offers "Restart now". Renders the control and status only; the caller
 * wraps it in a settings row. */
export function ComputeDeviceSetting({ bridge }: { bridge: ComputeBridge }) {
  const [info, setInfo] = useState<ComputeInfo | null>(null);
  const [saved, setSaved] = useState<ComputeChoice | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [restarting, setRestarting] = useState(false);

  useEffect(() => {
    let cancelled = false;
    bridge
      .get()
      .then((i) => {
        if (cancelled) return;
        setInfo(i);
        setSaved(i.choice);
      })
      .catch((e: unknown) => !cancelled && setError(e instanceof Error ? e.message : String(e)));
    return () => {
      cancelled = true;
    };
  }, [bridge]);

  if (error && !info) return <div className="settings-error">{error}</div>;
  if (!info || saved == null) return <p className="settings-loading">Loading…</p>;

  // The saved choice differs from what this launch started with.
  const pending = saved !== info.choice;

  async function choose(choice: ComputeChoice) {
    setError(null);
    try {
      await bridge.set(choice);
      setSaved(choice);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  async function restart() {
    setRestarting(true);
    try {
      await bridge.restart();
    } catch (e) {
      setRestarting(false);
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  const activeName = info.active ? FLAVOR_NAMES[info.active] ?? info.active : null;
  return (
    <div className="settings-compute">
      <p className="settings-status">{platformNote(info)}</p>
      <select
        id="settings-compute-device"
        className="settings-speed-select"
        value={saved}
        disabled={restarting}
        onChange={(e) => void choose(e.target.value as ComputeChoice)}
      >
        {info.choices.map((c) => (
          <option key={c} value={c}>
            {optionLabel(c, info)}
          </option>
        ))}
      </select>
      {activeName && (
        <p className="settings-status" role="status">
          Running on: {activeName}
          {info.overridden ? " (set by KOTOBA_FLAVOR, which overrides this setting)" : ""}
          {!info.overridden && info.fallbackFrom ? ` (no ${LABELS[info.fallbackFrom]} found)` : ""}
        </p>
      )}
      {pending && (
        <p className="settings-status">
          Applies after a restart.{" "}
          <button type="button" className="settings-library-choose-button" disabled={restarting} onClick={() => void restart()}>
            {restarting ? "Restarting…" : "Restart now"}
          </button>
        </p>
      )}
      {error && <div className="settings-error">{error}</div>}
    </div>
  );
}
