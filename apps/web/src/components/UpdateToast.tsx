import { useCallback, useEffect, useState } from "react";
import { getDesktopBridge } from "../lib/desktop";
import { Toast, type ToastMessage } from "./Toast";

/** Desktop only: says so when the weekly update check (Settings > Updates,
 * off by default) found a new version. Stays longer than other toasts,
 * since nothing the user did led to it. */
export function UpdateToast({ onView }: { onView: () => void }) {
  const [version, setVersion] = useState<string | null>(null);
  const [toast, setToast] = useState<ToastMessage | null>(null);
  const close = useCallback(() => setVersion(null), []);

  useEffect(() => getDesktopBridge()?.updates?.onFound((u) => setVersion(u.version)), []);

  useEffect(() => {
    setToast(version ? { text: `Kotoba ${version} is available`, action: { label: "What's new", onClick: onView } } : null);
    // Only a new version replaces the toast (and restarts its timer), not a
    // re-render of the app with a new `onView`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [version]);

  return <Toast toast={toast} onClose={close} durationMs={30_000} />;
}
