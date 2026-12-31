import { useState, type ReactNode } from "react";
import { getDesktopBridge } from "../lib/desktop";
import { Button, Notice } from "../ui";
import { useGpuSetup } from "./useGpuSetup";

/** On the library page: a new install runs on the CPU, so that it is there
 * quickly; this offers the graphics card once, and says how getting it ready
 * goes. That is also shown after an update that needs other packages for it. Settings > Performance has the same, with more to it. */
export function GpuBanner({ onSettings }: { onSettings: () => void }) {
  const notice = useGpuNotice(onSettings);
  return notice && <div className="status-banner">{notice}</div>;
}

function useGpuNotice(onSettings: () => void): ReactNode {
  const gpu = useGpuSetup();
  // What was closed with the cross, until something else happens.
  const [hidden, setHidden] = useState<string | null>(null);
  if (!gpu || hidden === gpu.phase) return null;
  const compute = getDesktopBridge()?.compute;
  const card = `${gpu.name} graphics card`;
  const hide = { dismissLabel: "Hide this", onDismiss: () => setHidden(gpu.phase) };

  if (gpu.phase === "idle") {
    if (!gpu.offer) return null;
    return (
      <Notice
        role="status"
        action={
          <>
            <Button size="sm" variant="quiet" onClick={() => void compute?.laterGpu?.()}>
              Not now
            </Button>
            <Button size="sm" onClick={() => void compute?.startGpu?.()}>
              Download
            </Button>
          </>
        }
      >
        Kotoba can make audio much faster on your {card}. It needs about {gpu.gb} GB, and you can go on reading meanwhile.
      </Notice>
    );
  }
  if (gpu.phase === "downloading") {
    return (
      <Notice status="busy" {...hide}>
        Getting your {card} ready, {Math.floor((gpu.fraction ?? 0) * 100)}%. Until then the voice runs on the processor.
      </Notice>
    );
  }
  if (gpu.phase === "ready") {
    return (
      <Notice role="status" action={<Button size="sm" onClick={() => void compute?.restart()}>Restart now</Button>} {...hide}>
        Your {card} is ready. Kotoba uses it from the next start.
      </Notice>
    );
  }
  return (
    <Notice role="status" status="error" action={<Button size="sm" onClick={onSettings}>Show</Button>} {...hide}>
      Your {card} can’t be used yet, so the voice runs on the processor.
    </Notice>
  );
}
