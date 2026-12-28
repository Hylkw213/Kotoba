import { useEffect, useState } from "react";
import { getDesktopBridge, type SetupStatus } from "../lib/desktop";
import { firstFolder, setFirstFolder } from "../lib/firstFolder";
import { Button, ButtonRow, ErrorText, Modal, ProgressBar, SectionTitle } from "../ui";
import { IconFolder } from "../ui/icons";
import "../setup.css";

/** The desktop app's first-run setup, as a popup over the app: on the first
 * launch (or one that was closed before setup finished) the window opens
 * straight into Kotoba while the Python runtime and models download, and
 * this shows how far along that is. The desktop reloads the page once the
 * api is up, so after that `get()` says "ready" and nothing renders. Outside
 * the desktop app (or in an older shell without `setup`) it renders nothing.
 *
 * A new user is asked for the books folder here, while the download runs:
 * that is all Kotoba needs to know, and then nobody has to wait for it. It
 * can't be hidden, since no page works before the api does.
 */
export function SetupDialog() {
  const bridge = getDesktopBridge()?.setup;
  const [status, setStatus] = useState<SetupStatus | null>(null);
  // Latched: a later status from the same run may not repeat it.
  const [resumed, setResumed] = useState(false);

  useEffect(() => {
    if (!bridge) return;
    let live = true;
    const apply = (s: SetupStatus) => {
      if (!live) return;
      setStatus(s);
      if (s.resumed) setResumed(true);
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

  const isError = status.phase === "error";
  const returning = status.returning === true;
  const title = isError
    ? (status.text ?? "Setup couldn’t finish")
    : status.phase === "ready"
      ? "Kotoba is ready"
      : returning
        ? "Getting Kotoba ready"
        : "Setting up Kotoba";

  return (
    <Modal title={title} titleId="setup-title" className="setup-dialog" overlayClassName="setup-overlay">
      <div className="setup-body">
        {isError ? (
          <SetupError status={status} onAction={(id, payload) => bridge.action(id, payload)} />
        ) : (
          <>
            <p className="setup-intro">
              {resumed
                ? "Continuing where the last setup stopped. "
                : returning
                  ? "This version needs some new parts. Your books and settings stay as they are. "
                  : "Kotoba is downloading what it needs to read aloud on this computer. This only happens once. "}
              You can close Kotoba at any time: it picks up from here next time.
            </p>
            <div className="setup-progress">
              <ProgressBar size="md" value={fraction == null ? null : fraction * 100} label="Setup progress" valueText={pct == null ? undefined : `${pct}%, ${status.text ?? ""}`} />
              <div className="setup-step">
                <span className="setup-step-text">{status.phase === "ready" ? "Done" : status.text}</span>
                {pct != null && <span className="setup-pct">{pct}%</span>}
              </div>
              {/* Always there, so the dialog doesn't change height with every step. */}
              <div className="setup-detail">{status.phase === "progress" ? status.detail : ""}</div>
            </div>
            {!returning && <BooksFolder />}
          </>
        )}
      </div>
    </Modal>
  );
}

/** "Where are your books?" during the download. The answer is kept until the
 * api is there to save it (`WelcomeDialog`). */
function BooksFolder() {
  const [folder, setFolder] = useState(firstFolder);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function pick(): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      const chosen = await getDesktopBridge()?.pickFolder(folder ?? undefined);
      if (chosen) {
        setFirstFolder(chosen);
        setFolder(chosen);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="setup-books" aria-labelledby="setup-books-title">
      <SectionTitle id="setup-books-title" className="setup-books-title">{folder ? "Your books" : "Where are your books?"}</SectionTitle>
      {folder ? (
        <div className="setup-folder" role="status">
          <IconFolder />
          <div className="setup-folder-text">
            <div className="setup-folder-name">{folder.split(/[\\/]/).filter(Boolean).pop() ?? folder}</div>
            <div className="setup-detail" title={folder}>
              {folder}
            </div>
          </div>
          <Button size="sm" disabled={busy} onClick={() => void pick()}>
            Change
          </Button>
        </div>
      ) : (
        <p className="setup-intro">Pick the folder with your books now, and they are here when setup is done. No books yet? An empty folder is fine.</p>
      )}
      {error && <ErrorText>{error}</ErrorText>}
      {!folder && (
        <ButtonRow align="end">
          <Button variant="primary" size="lg" disabled={busy} onClick={() => void pick()}>
            <IconFolder />
            Choose folder
          </Button>
        </ButtonRow>
      )}
    </section>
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
          <Button size="sm" onClick={() => onAction("copy", status.command)}>
            Copy
          </Button>
        </div>
      )}
      {rest && (
        <details className="setup-error-details">
          <summary>Show details</summary>
          <pre>{rest}</pre>
        </details>
      )}
      <ButtonRow align="end">
        {buttons.map((b, i) => (
          <Button
            key={b.id}
            variant={i === 0 ? "primary" : "secondary"}
            size="lg"
            onClick={() => onAction(b.id)}
          >
            {b.label}
          </Button>
        ))}
      </ButtonRow>
    </>
  );
}
