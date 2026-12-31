import { useEffect, useState } from "react";
import { getDesktopBridge, type SetupStatus } from "../lib/desktop";
import { isOpening, pickFolder, setupPercent, useSetupStore } from "../store/setup";
import { Button, ButtonRow, ErrorText, Modal, ProgressBar, SectionTitle } from "../ui";
import { IconFolder } from "../ui/icons";
import { BooksFolderChoice, BooksFolderHint } from "./BooksFolderChoice";
import { CommandToCopy } from "./CommandToCopy";
import { ErrorDetails } from "./ErrorDetails";
import "../setup.css";

/** Getting Kotoba ready, when nothing works until that is done: on Windows
 * (`blocking`), and when it failed before a book could be opened. Everywhere
 * else it goes on behind the app in use (`SetupNotice`, ADR 58).
 *
 * On Windows the desktop reloads the page once the api is up, so after that
 * the status is "ready" and nothing renders. A new user is asked for the
 * books folder here, while the download runs.
 */
export function SetupDialog() {
  const bridge = getDesktopBridge()?.setup;
  const status = useSetupStore((s) => s.status);
  // Latched: a later status from the same run may not repeat it.
  const [resumed, setResumed] = useState(false);
  useEffect(() => {
    if (status?.resumed) setResumed(true);
  }, [status?.resumed]);

  if (!bridge || !status) return null;
  // "ready" pushed during setup is shown for the moment before the reload.
  const done = status.phase === "ready" && status.blocking && status.fraction != null;
  if (!done && !(isOpening(status) && (status.blocking || status.phase === "error"))) return null;

  const pct = setupPercent(status);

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
              <ProgressBar size="md" value={pct} label="Setup progress" valueText={pct == null ? undefined : `${pct}%, ${status.text ?? ""}`} />
              <div className="setup-step">
                <span className="setup-step-text">{status.phase === "ready" ? "Done" : status.text}</span>
                {pct != null && <span className="setup-pct">{pct}%</span>}
              </div>
              {/* Always there, so the dialog doesn't change height with every step. */}
              <div className="setup-detail">{status.phase === "progress" ? status.detail : ""}</div>
            </div>
            {!status.library && !returning && <BooksFolder />}
          </>
        )}
      </div>
    </Modal>
  );
}

/** "Where are your books?" during the download. The answer is kept until the
 * api is there to save it (`useFirstStart`). */
function BooksFolder() {
  const folder = useSetupStore((s) => s.folder);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function change(): Promise<void> {
    setBusy(true);
    setError(null);
    try {
      const chosen = await getDesktopBridge()?.pickFolder(folder ?? undefined);
      if (chosen) pickFolder(chosen);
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
          <Button size="sm" disabled={busy} onClick={() => void change()}>
            Change
          </Button>
        </div>
      ) : (
        <>
          <p className="setup-intro">
            <BooksFolderHint />
          </p>
          <BooksFolderChoice onFolder={pickFolder} />
        </>
      )}
      {error && <ErrorText>{error}</ErrorText>}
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
      {status.command && <CommandToCopy command={status.command} onCopy={() => onAction("copy", status.command)} />}
      <ErrorDetails details={rest} />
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
