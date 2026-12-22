import { useEffect, useState } from "react";
import { getDesktopBridge, type SetupStatus } from "../lib/desktop";
import "../setup.css";

/** The desktop app's first-run setup, as a popup over the app: on the first
 * launch (or one that was closed before setup finished) the window opens
 * straight into Kotoba while the Python runtime and models download, and
 * this shows how far along that is. The desktop reloads the page once the
 * api is up, so after that `get()` says "ready" and nothing renders. Outside
 * the desktop app (or in an older shell without `setup`) it renders nothing.
 */
export function SetupDialog() {
  const bridge = getDesktopBridge()?.setup;
  const [status, setStatus] = useState<SetupStatus | null>(null);
  // Latched: a later status from the same run may not repeat it.
  const [resumed, setResumed] = useState(false);
  const [minimized, setMinimized] = useState(false);

  useEffect(() => {
    if (!bridge) return;
    let live = true;
    const apply = (s: SetupStatus) => {
      if (!live) return;
      setStatus(s);
      if (s.resumed) setResumed(true);
      // An error always needs seeing.
      if (s.phase === "error") setMinimized(false);
    };
    const off = bridge.onStatus(apply);
    bridge
      .get()
      .then(apply)
      .catch(() => undefined);
    return () => {
      live = false;
      off();
    };
  }, [bridge]);

  if (!bridge || !status) return null;
  // "ready" from get() means there's no setup at all; "ready" pushed during
  // setup is shown for the moment before the reload.
  if (status.phase === "ready" && status.fraction == null) return null;

  const fraction = typeof status.fraction === "number" ? Math.max(0, Math.min(1, status.fraction)) : null;
  const pct = fraction == null ? null : Math.floor(fraction * 100);

  if (minimized && status.phase === "progress") {
    return (
      <button
        type="button"
        className="setup-pill"
        onClick={() => setMinimized(false)}
        aria-label={`Setting up Kotoba${pct == null ? "" : `, ${pct}%`}. Show details`}
      >
        <span className="setup-pill-spinner" aria-hidden="true" />
        Setting up Kotoba{pct == null ? "…" : ` · ${pct}%`}
      </button>
    );
  }

  const isError = status.phase === "error";
  const title = isError ? (status.text ?? "Setup couldn’t finish") : status.phase === "ready" ? "Kotoba is ready" : "Setting up Kotoba";

  return (
    <div className="modal-overlay setup-overlay">
      <div className="modal setup-dialog" role="dialog" aria-modal="true" aria-labelledby="setup-title">
        <div className="modal-header">
          <h2 id="setup-title">{title}</h2>
          {!isError && status.phase === "progress" && (
            <button type="button" className="setup-hide" onClick={() => setMinimized(true)}>
              Hide
            </button>
          )}
        </div>
        <div className="setup-body">
          {isError ? (
            <SetupError status={status} onAction={(id, payload) => bridge.action(id, payload)} />
          ) : (
            <>
              <p className="setup-intro">
                {resumed
                  ? "Continuing where the last setup stopped."
                  : "Kotoba is downloading the speech engine it needs to read aloud. This only happens once."}{" "}
                You can close Kotoba at any time: it picks up from here next time.
              </p>
              <div
                className={`setup-bar${pct == null ? " setup-bar-indeterminate" : ""}`}
                role="progressbar"
                aria-valuemin={0}
                aria-valuemax={100}
                aria-valuenow={pct ?? undefined}
                aria-label="Setup progress"
              >
                {pct != null && <div className="setup-bar-fill" style={{ width: `${fraction! * 100}%` }} />}
              </div>
              <div className="setup-step">
                <span className="setup-step-text">{status.phase === "ready" ? "Done" : status.text}</span>
                {pct != null && <span className="setup-pct">{pct}%</span>}
              </div>
              {status.detail && status.phase === "progress" && <div className="setup-detail">{status.detail}</div>}
            </>
          )}
        </div>
      </div>
    </div>
  );
}

/** An error's detail as [sentence shown as text, the rest folded away]: a
 * short first paragraph is meant for people ("Missing: ffmpeg"), what
 * follows (uv's or the api's output) for "Show details". */
export function splitDetail(detail: string | undefined): [string, string] {
  if (!detail) return ["", ""];
  const cut = detail.indexOf("\n\n");
  const first = cut === -1 ? detail : detail.slice(0, cut);
  if (first.length > 300 || first.includes("\n")) return ["", detail];
  return [first, cut === -1 ? "" : detail.slice(cut + 2)];
}

function SetupError({ status, onAction }: { status: SetupStatus; onAction: (id: string, payload?: string) => void }) {
  const buttons = status.buttons ?? [{ id: "retry", label: "Retry" }];
  const [lead, rest] =
    status.advice != null || status.details != null
      ? [status.advice ?? "", status.details ?? ""]
      : splitDetail(status.detail);
  return (
    <>
      {lead && <p className="setup-intro">{lead}</p>}
      {status.command && (
        <div className="setup-command">
          <code>{status.command}</code>
          <button type="button" onClick={() => onAction("copy", status.command)}>
            Copy
          </button>
        </div>
      )}
      {rest && (
        <details className="setup-error-details">
          <summary>Show details</summary>
          <pre>{rest}</pre>
        </details>
      )}
      <div className="setup-actions">
        {buttons.map((b, i) => (
          <button
            key={b.id}
            type="button"
            className={i === 0 ? "settings-save setup-primary" : "settings-save"}
            onClick={() => onAction(b.id)}
          >
            {b.label}
          </button>
        ))}
      </div>
    </>
  );
}
