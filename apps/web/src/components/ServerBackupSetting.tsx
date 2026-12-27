import { useCallback, useEffect, useRef, useState } from "react";
import * as api from "../api/client";
import type { BackupEstimate, BackupStatus } from "../api/types";
import type { ChosenBackup } from "../lib/desktop";
import { formatBytes } from "../lib/format";
import { server, type ServerBackupFile, type ServerBackups } from "../lib/server";
import { applyWindowSettings, collectWindowSettings } from "../lib/windowSettings";
import { BackupRunning, contents } from "./BackupSetting";
import { SettingItem, SettingsGroup } from "./settingsUi";
import { Button, ButtonLink, ErrorText, FilePicker, Hint, NumberField, Select, Switch } from "../ui";

const POLL_MS = 500;
const RESTART_POLL_MS = 1500;
const RESTART_MAX_MS = 3 * 60_000;
const message = (e: unknown) => (e instanceof Error ? e.message : String(e));
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

/** Always-on server only: Settings > Backup. The files stay on the server;
 * the nightly ones are made by apps/desktop/src/server/backups.js. */
export function ServerBackupSetting() {
  const [saved, setSaved] = useState<ServerBackups | null>(null);
  const [status, setStatus] = useState<BackupStatus | null>(null);
  const [estimate, setEstimate] = useState<BackupEstimate | null>(null);
  const [audio, setAudio] = useState(false);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [chosen, setChosen] = useState<ChosenBackup | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const mounted = useRef(true);

  const refresh = useCallback(async () => {
    const [b, s] = await Promise.all([server.backups(), api.getBackupStatus()]);
    setSaved(b);
    setStatus(s);
  }, []);

  useEffect(() => {
    mounted.current = true;
    refresh().catch((e) => setError(message(e)));
    api.getBackupEstimate().then(setEstimate, () => {}); // the sizes are a nicety
    return () => {
      mounted.current = false;
    };
  }, [refresh]);

  const running = status?.state === "running";
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => void refresh().catch(() => {}), POLL_MS); // a missed poll: the next one tells
    return () => clearInterval(timer);
  }, [running, refresh]);

  /** Runs one thing at a time, and shows what went wrong. */
  async function run(what: string, fn: () => Promise<unknown>) {
    setBusy(what);
    setError(null);
    try {
      await fn();
      await refresh();
    } catch (e) {
      setError(message(e));
    } finally {
      setBusy(null);
    }
  }

  async function restart(s: BackupStatus) {
    await server.restart();
    if (s.window_settings) applyWindowSettings(s.window_settings);
    // Gone for a few seconds, then back with how it went.
    const until = Date.now() + RESTART_MAX_MS;
    while (mounted.current && Date.now() < until) {
      await sleep(RESTART_POLL_MS);
      const now = await api.getBackupStatus().catch(() => null);
      if (now?.last_restore && now.state !== "ready") return window.location.reload();
    }
    if (mounted.current) throw new Error("Kotoba didn't come back. Look at the server's log: docker compose logs api");
  }

  if (!saved || !status) return error ? <ErrorText as="div" className="settings-error">{error}</ErrorText> : <p className="settings-loading">Loading…</p>;
  if (running) return <BackupRunning status={status} onCancel={() => void run("cancel", api.cancelBackup)} />;

  const problem = error ?? (status.state === "failed" ? status.error : null);
  if (status.state === "ready")
    return (
      <SettingsGroup>
        <div className="settings-backup" role="status">
          <p className="settings-label">{busy === "restart" ? "Restarting Kotoba…" : "The backup is ready"}</p>
          <Hint className="settings-desc">
            It replaces the library when Kotoba restarts, which takes a few seconds. What anyone does before that is not
            kept.
          </Hint>
          <div className="settings-backup-actions">
            <Button disabled={!!busy} onClick={() => void run("restart", () => restart(status))}>Restart now</Button>
            <Button disabled={!!busy} onClick={() => void run("cancel", api.cancelBackup)}>Keep the current library</Button>
          </div>
          {error && <ErrorText as="div" className="settings-error">{error}</ErrorText>}
        </div>
      </SettingsGroup>
    );

  function fileRow(f: ServerBackupFile) {
    const picked = chosen?.name === f.name ? chosen : null;
    return (
      <div key={f.name} className="settings-backup">
        <p className="settings-label">{new Date(f.at).toLocaleString()}</p>
        <Hint className="settings-desc">{f.name}, {formatBytes(f.bytes)}{f.nightly ? ", nightly" : ""}</Hint>
        {picked ? (
          <>
            <Hint className="settings-desc">
              {contents(picked)}, made with Kotoba {picked.app_version}, {picked.audio ? "with" : "without"} prepared audio.{" "}
              <strong>Restoring replaces everything on this server</strong>, for every phone and browser. Kotoba
              restarts to finish.
            </Hint>
            <div className="settings-backup-actions">
              <Button variant="danger" disabled={!!busy} onClick={() => void run("restore", () => server.restore(f.name).then(() => setChosen(null)))}>
                Replace the library
              </Button>
              <Button disabled={!!busy} onClick={() => setChosen(null)}>Cancel</Button>
            </div>
          </>
        ) : (
          <div className="settings-backup-actions">
            <ButtonLink href={server.backupUrl(f.name)} download={f.name}>Download</ButtonLink>
            <Button disabled={!!busy} onClick={() => void run("inspect", async () => setChosen(await server.backupContents(f.name)))}>Restore…</Button>
            {deleting === f.name ? (
              <>
                <Button variant="danger" disabled={!!busy} onClick={() => void run("delete", () => server.deleteBackup(f.name))}>Delete this backup</Button>
                <Button onClick={() => setDeleting(null)}>Keep</Button>
              </>
            ) : (
              <Button variant="danger" onClick={() => setDeleting(f.name)}>Delete</Button>
            )}
          </div>
        )}
      </div>
    );
  }

  const hours = Array.from({ length: 24 }, (_, h) => h);
  return (
    <>
      {problem && <ErrorText as="div" className="settings-error">{problem}</ErrorText>}
      {status.last_restore === "ok" && <p className="settings-status" role="status">The backup was restored.</p>}
      {status.last_restore === "failed" && (
        <ErrorText as="div" className="settings-error">
          The backup couldn&apos;t be put in place, so the library is as it was before. The log has the details.
        </ErrorText>
      )}
      <SettingsGroup title="Every night">
        <SettingItem
          label="Back up every night"
          description="Books, reading positions, bookmarks, collections, stats, settings and your own voices, without the prepared audio. They are on the server's own disk: download one now and then to keep it somewhere else."
          htmlFor="server-backup-on"
          status={saved.lastAt ? { id: "server-backup-last", text: `Last one: ${new Date(saved.lastAt).toLocaleString()}` } : undefined}
          error={saved.error && `The last one failed: ${saved.error}`}
        >
          <Switch id="server-backup-on" checked={saved.on} disabled={!!busy} onChange={(on) => void run("save", () => server.setBackups({ on }))} />
        </SettingItem>
        {saved.on && (
          <>
            <SettingItem label="At" description={`${saved.timeZone.replace(/_/g, " ")} time. Later, if the server is off then.`} htmlFor="server-backup-hour">
              <Select id="server-backup-hour" size="sm" value={saved.hour} disabled={!!busy} onChange={(e) => void run("save", () => server.setBackups({ hour: Number(e.target.value) }))}>
                {hours.map((h) => <option key={h} value={h}>{String(h).padStart(2, "0")}:00</option>)}
              </Select>
            </SettingItem>
            <SettingItem label="Keep the last" description="Older nightly ones are deleted. Backups you make or add stay." htmlFor="server-backup-keep">
              <NumberField id="server-backup-keep" value={saved.keep} unit="backups" min={1} max={365} disabled={!!busy} onCommit={(keep) => keep && void run("save", () => server.setBackups({ keep }))} />
            </SettingItem>
          </>
        )}
      </SettingsGroup>

      <SettingsGroup title="Now">
        <SettingItem
          label="Back up now"
          status={estimate ? { id: "server-backup-size", text: `${contents(estimate)}, about ${formatBytes(estimate.base_bytes + (audio ? estimate.audio_bytes : 0))}` } : undefined}
        >
          <Button disabled={!!busy} onClick={() => void run("create", () => server.backUp({ audio, library: false, windowSettings: collectWindowSettings() }))}>Back up</Button>
        </SettingItem>
        <SettingItem label="Include prepared audio" description="Without it, books are prepared again after a restore." htmlFor="server-backup-audio">
          <Switch id="server-backup-audio" checked={audio} disabled={!!busy} onChange={setAudio} />
        </SettingItem>
        <SettingItem label="Add a backup" description="From this device, also one the desktop app made: then restore it below.">
          <FilePicker
            accept=".zip"
            disabled={!!busy}
            onChange={(e) => {
              const file = e.target.files?.[0];
              e.target.value = "";
              if (file) void run("add", () => server.addBackup(file));
            }}
          >
            {busy === "add" ? "Adding…" : "Choose file…"}
          </FilePicker>
        </SettingItem>
      </SettingsGroup>

      <SettingsGroup title="Backups on the server">
        {saved.files.length === 0 && <p className="settings-loading">None yet.</p>}
        {saved.files.map(fileRow)}
      </SettingsGroup>
    </>
  );
}
