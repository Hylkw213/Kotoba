import { useCallback, useEffect, useState } from "react";
import { getDesktopBridge } from "../lib/desktop";
import { Toast, type ToastMessage } from "./Toast";

type Notice = { kind: "found" | "ready"; version: string };

/** Desktop only: says so when the weekly update check (Settings > General,
 * off by default) found a new version, and when a version the user chose
 * to install is downloaded and ready to start (ADR 0047). Stays longer
 * than other toasts, since it can come while the user is doing something
 * else. */
export function UpdateToast({ onView }: { onView: () => void }) {
  const [notice, setNotice] = useState<Notice | null>(null);
  const [toast, setToast] = useState<ToastMessage | null>(null);
  const close = useCallback(() => setNotice(null), []);

  useEffect(() => {
    const updates = getDesktopBridge()?.updates;
    if (!updates) return;
    const offFound = updates.onFound((u) => setNotice({ kind: "found", version: u.version }));
    let wasReady = false;
    const offInstall = updates.onInstall?.((s) => {
      const ready = s.phase === "ready" && !!s.version;
      if (ready && !wasReady) setNotice({ kind: "ready", version: s.version! });
      wasReady = ready;
    });
    return () => {
      offFound();
      offInstall?.();
    };
  }, []);

  useEffect(() => {
    if (!notice) setToast(null);
    else if (notice.kind === "found")
      setToast({ text: `Kotoba ${notice.version} is available`, action: { label: "What's new", onClick: onView } });
    else
      setToast({
        text: `Kotoba ${notice.version} is ready to install`,
        action: { label: "Restart to update", onClick: () => void getDesktopBridge()?.updates?.restart?.() },
      });
    // Only a new notice replaces the toast (and restarts its timer), not a
    // re-render of the app with a new `onView`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [notice]);

  return <Toast toast={toast} onClose={close} durationMs={30_000} />;
}
