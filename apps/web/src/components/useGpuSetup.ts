import { useEffect, useState } from "react";
import { getDesktopBridge, type GpuSetup } from "../lib/desktop";

/** The graphics card Kotoba could use but doesn't yet, and how far setting
 * it up is. Null: none, in use already, or not the desktop app. */
export function useGpuSetup(): GpuSetup | null {
  const [gpu, setGpu] = useState<GpuSetup | null>(null);
  useEffect(() => {
    const compute = getDesktopBridge()?.compute;
    if (!compute?.onGpu) return;
    let heard = false;
    let live = true;
    const off = compute.onGpu((g) => {
      heard = true;
      setGpu(g);
    });
    compute.get().then(
      (info) => live && !heard && setGpu(info.gpu ?? null),
      () => {},
    );
    return () => {
      live = false;
      off();
    };
  }, []);
  return gpu;
}
