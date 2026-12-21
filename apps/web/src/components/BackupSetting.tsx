import { useEffect, useRef, useState } from "react";
import * as api from "../api/client";
import type { BackupEstimate, BackupStatus } from "../api/types";
import type { BackupBridge, BridgeResult, ChosenBackup, KotobaDesktopBridge } from "../lib/desktop";
import { applyWindowSettings, collectWindowSettings } from "../lib/windowSettings";
import { ProgressBar } from "./ProgressBar";
import { SettingItem, SettingsGroup, Switch } from "./settingsUi";

const POLL_MS = 500;

function formatBytes(n: number): string {
  if (n >= 1e9) return `${(n / 1e9).toFixed(1)} GB`;
  if (n >= 1e6) return `${Math.round(n / 1e6)} MB`;
  return `${Math.max(1, Math.round(n / 1e3))} KB`;
}

const books = (n: number) => `${n} ${n === 1 ? "book" : "books"}`;
/** "7 books", and the voices the user made if there are any. */
const contents = (c: { books: number; voices: number }) =>
  c.voices ? `${books(c.books)} and ${c.voices} ${c.voices === 1 ? "voice" : "voices"} you made` : books(c.books);
const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** Desktop only: the Backup pane (ADR 0042). The main process owns the file
 * dialogs and paths; this follows the job by polling. */
export function BackupSetting({ desktop, bridge }: { desktop: KotobaDesktopBridge; bridge: BackupBridge }) {
  const [estimate, setEstimate] = useState<BackupEstimate | null>(null);
  const [status, setStatus] = useState<BackupStatus | null>(null);
  const [audio, setAudio] = useState(false);
  const [library, setLibrary] = useState(false);
  const [chosen, setChosen] = useState<ChosenBackup | null>(null);
  const [folder, setFolder] = useState<string | null>(null);
  const [busy, setBusy] = useState(false); // a dialog is open, or a job is being started
  const [error, setError] = useState<string | null>(null);
  const restarting = useRef(false);

  useEffect(() => {
    let cancelled = false;
    api
      .getBackupEstimate()
      .then((e) => !cancelled && setEstimate(e))
      .catch(() => {}); // the sizes are a nicety
    api
      .getBackupStatus()
      .then((s) => !cancelled && setStatus(s))
      .catch((e: unknown) => !cancelled && setError(message(e)));
    return () => {
      cancelled = true;
    };
  }, []);

  const running = status?.state === "running";
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => {
      api.getBackupStatus().then(setStatus, () => {}); // a missed poll: the next one tells
    }, POLL_MS);
    return () => clearInterval(timer);
  }, [running]);

  async function restart(s: BackupStatus) {
    if (restarting.current) return;
    restarting.current = true;
    if (s.window_settings) applyWindowSettings(s.window_settings);
    const result = await bridge.restart().catch((e: unknown) => ({ error: message(e) }));
    if (result.error !== undefined) {
      restarting.current = false;
      setError(result.error);
    }
  }

  /** Runs one bridge call; its value, or undefined after showing the error. */
  async function call<T>(fn: () => Promise<BridgeResult<T>>): Promise<T | undefined> {
    setBusy(true);
    setError(null);
    // The api reports how the last job ended until the next one starts; next
    // to a newly chosen file that would look like it is about that file.
    setStatus((s) => (s && ["done", "failed", "cancelled"].includes(s.state) ? { ...s, state: "idle" } : s));
    try {
      const result = await fn();
      if (result.error === undefined) return result.value;
      setError(result.error);
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(false);
    }
    return undefined;
  }

  async function refresh() {
    try {
      setStatus(await api.getBackupStatus());
    } catch (e) {
      setError(message(e));
    }
  }

  async function backUp() {
    const started = await call(() => bridge.create({ audio, library, windowSettings: collectWindowSettings() }));
    if (started) await refresh();
  }

  async function choose() {
    const found = await call(() => bridge.choose());
    if (!found) return;
    setChosen(found);
    // Without its books in the backup, a folder that isn't here is no use.
    setFolder(found.library_files > 0 || found.library_folder_exists ? found.library_folder : null);
  }

  async function restore() {
    const started = await call(() => bridge.restore(folder));
    if (!started) return;
    setChosen(null);
    await refresh();
  }

  async function chooseFolder() {
    try {
      const picked = await desktop.pickFolder(folder ?? undefined);
      if (picked) setFolder(picked);
    } catch (e) {
      setError(message(e));
    }
  }

  async function cancel() {
    try {
      setStatus(await api.cancelBackup());
    } catch (e) {
      setError(message(e));
    }
  }

  if (!status) return error ? <div className="settings-error">{error}</div> : <p className="settings-loading">Loading…</p>;

  if (running) {
    const { done_bytes: done, total_bytes: total, kind } = status;
    const what = kind === "restore" ? "Unpacking the backup" : "Backing up";
    return (
      <SettingsGroup>
        <div className="settings-backup">
          <ProgressBar
            fraction={total ? done / total : 0}
            indeterminate={!total || done >= total}
            stage={what}
            label={total ? `${what}: ${formatBytes(done)} of ${formatBytes(total)}` : `${what}…`}
            onCancel={() => void cancel()}
          />
          <p className="settings-desc">
            {kind === "restore"
              ? "Your current library stays as it is until this is done."
              : "You can keep listening. Closing Kotoba stops the backup."}
          </p>
        </div>
      </SettingsGroup>
    );
  }

  if (status.state === "ready") {
    return (
      <SettingsGroup>
        <div className="settings-backup" role="status">
          <p className="settings-label">The backup is ready</p>
          <p className="settings-desc">
            It replaces your library when Kotoba restarts. What you do before that is not kept.
          </p>
          <div className="settings-backup-actions">
            <button type="button" className="settings-voice-button" onClick={() => void restart(status)}>
              Restart now
            </button>
            <button type="button" className="settings-voice-button" onClick={() => void cancel()}>
              Keep my current library
            </button>
          </div>
          {error && <div className="settings-error" role="alert">{error}</div>}
        </div>
      </SettingsGroup>
    );
  }

  const size = estimate
    ? estimate.base_bytes + (audio ? estimate.audio_bytes : 0) + (library ? estimate.library_bytes : 0)
    : null;
  const failure = error ?? (status.state === "failed" ? status.error : null);
  return (
    <>
      {failure && <div className="settings-error" role="alert">{failure}</div>}
      {status.state === "done" && !failure && <p className="settings-status" role="status">The backup is done.</p>}
      {status.state === "done" && !failure && status.kind === "backup" && status.library_unreadable.length > 0 && (
        <div className="settings-error" role="alert">
          {status.library_unreadable.length === 1
            ? "One book in your library folder couldn't be read, so it isn't in the backup:"
            : `${status.library_unreadable.length} books in your library folder couldn't be read, so they aren't in the backup:`}
          <ul>
            {status.library_unreadable.map((name) => <li key={name}>{name}</li>)}
          </ul>
        </div>
      )}
      {status.state === "cancelled" && !failure && (
        <p className="settings-status" role="status">
          {status.kind === "restore" ? "Nothing was restored. Your library is as it was." : "The backup was cancelled."}
        </p>
      )}
      {status.last_restore === "ok" && <p className="settings-status" role="status">Your backup was restored.</p>}
      {status.last_restore === "failed" && (
        <div className="settings-error" role="alert">
          The backup couldn't be put in place, so your library is as it was before. The log has the details.
        </div>
      )}

      <SettingsGroup title="Back up">
        <SettingItem
          label="Back up your library"
          description="One file with your books, reading positions, bookmarks, collections, listening stats, settings and the voices you made. Paired phones are not in it."
          status={
            size != null && estimate
              ? { id: "settings-backup-size", text: `${contents(estimate)}, about ${formatBytes(size)}` }
              : undefined
          }
        >
          <button type="button" className="settings-voice-button" disabled={busy} onClick={() => void backUp()}>
            Back up…
          </button>
        </SettingItem>
        <SettingItem
          label="Include prepared audio"
          description={`Without it, books are prepared again after a restore.${!estimate ? "" : estimate.audio_bytes ? ` Adds ${formatBytes(estimate.audio_bytes)}.` : " There is none yet."}`}
          htmlFor="settings-backup-audio"
        >
          <Switch id="settings-backup-audio" checked={audio} disabled={busy} onChange={setAudio} />
        </SettingItem>
        {!!estimate?.library_files && (
          <SettingItem
            label="Include the files in your library folder"
            description={`Kotoba has its own copy of every book, so this is only to bring the folder itself along. Adds ${formatBytes(estimate.library_bytes)}.`}
            htmlFor="settings-backup-library"
          >
            <Switch id="settings-backup-library" checked={library} disabled={busy} onChange={setLibrary} />
          </SettingItem>
        )}
      </SettingsGroup>

      <SettingsGroup title="Restore">
        {!chosen ? (
          <SettingItem
            label="Restore a backup"
            description="Shows what is in the file first. Restoring replaces everything in Kotoba; it doesn't add to it. Only the voices you made here stay."
          >
            <button type="button" className="settings-voice-button" disabled={busy} onClick={() => void choose()}>
              Restore…
            </button>
          </SettingItem>
        ) : (
          <div className="settings-backup">
            <p className="settings-label">{chosen.name}</p>
            <p className="settings-desc">
              {contents(chosen)}, made on {new Date(chosen.created_at).toLocaleString()} with Kotoba {chosen.app_version}.{" "}
              {chosen.audio ? "With prepared audio." : "Without prepared audio: books you had fully prepared go back in the queue."}
            </p>
            {chosen.had_library_folder && (
              <p className="settings-desc">
                Library folder: {folder ?? "none"}
                {chosen.library_files > 0 && folder ? ` (${chosen.library_files} files; files already there are kept)` : ""}{" "}
                <button type="button" className="settings-library-choose-button" disabled={busy} onClick={() => void chooseFolder()}>
                  Choose…
                </button>
              </p>
            )}
            <p className="settings-desc">
              <strong>This replaces {estimate?.books ? `the ${books(estimate.books)} and all settings` : "everything"} Kotoba has now.</strong>{" "}
              On a new computer, pair your phone again afterwards. Kotoba restarts to finish.
            </p>
            {!chosen.with_text && (
              <p className="settings-desc">
                This backup was made by an older Kotoba, without the books' text: afterwards Kotoba reads every book
                again, which keeps the computer busy for a while, roughly half a minute per book.
              </p>
            )}
            <div className="settings-backup-actions">
              <button type="button" className="settings-voice-button" disabled={busy} onClick={() => void restore()}>
                Replace my library
              </button>
              <button type="button" className="settings-voice-button" disabled={busy} onClick={() => setChosen(null)}>
                Cancel
              </button>
            </div>
          </div>
        )}
      </SettingsGroup>
    </>
  );
}
