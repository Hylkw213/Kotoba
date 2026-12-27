import { useCallback, useEffect, useState } from "react";
import * as api from "../api/client";
import type { Engine, GpuStatus } from "../api/types";
import { formatBytes, formatMemory } from "../lib/format";
import { server, type ServerBrowser, type ServerEvent, type ServerLog, type ServerStatus } from "../lib/server";
import { relativeTime } from "./PhonePanel";
import { ChangePassword } from "./ServerSignIn";
import { SettingItem, SettingsGroup } from "./settingsUi";
import { Button, ErrorText, Hint, SegmentedControl, StatusDot } from "../ui";

const REFRESH_MS = 10_000;
const message = (e: unknown) => (e instanceof Error ? e.message : String(e));

/** What happened, in words; null for what isn't worth a line. */
export function describeEvent(e: ServerEvent, phoneName: (id: string) => string): string | null {
  switch (e.type) {
    case "browser_signed_in": return `${e.browser} signed in from ${e.ip}`;
    case "wrong_password": return `Wrong password from ${e.ip}`;
    case "password_set": return "The password was changed";
    case "paired": return `${(e.device as { name?: string })?.name ?? "A phone"} signed in`;
    case "unpaired": return `${(e.device as { name?: string })?.name ?? "A phone"} signed out`;
    case "connected": return `${phoneName(String(e.deviceId))} connected`;
    case "disconnected": return `${phoneName(String(e.deviceId))} disconnected`;
    case "backup_made": return "Nightly backup made";
    case "backup_started": return "Backup started";
    case "backup_failed": return `Backup failed: ${e.message}`;
    case "restore_started": return `Restoring ${e.name}`;
    case "update_found": return `Kotoba ${e.version} is available`;
    case "started": return "Server started";
    case "stopped": return "Server stopped";
    case "error": return `Problem: ${e.message}`;
    default: return null;
  }
}

/** A phone or browser that is signed in, with a button to sign it out. */
function SignedIn({ name, detail, connected, onSignOut }: {
  name: string;
  detail: string;
  /** Undefined: a browser, which has no connection to speak of. */
  connected?: boolean;
  onSignOut?: () => Promise<unknown>;
}) {
  const [asking, setAsking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  return (
    <div className="settings-item">
      <div className="settings-item-text">
        <span className="settings-label">
          {connected !== undefined && <StatusDot tone={connected ? "ok" : "off"} />} {name}
        </span>
        <Hint className="settings-desc">{detail}</Hint>
        {error && <ErrorText className="settings-error">{error}</ErrorText>}
      </div>
      {onSignOut && (
        <div className="settings-item-control settings-backup-actions">
          {asking && <Button onClick={() => setAsking(false)}>Keep</Button>}
          <Button
            variant={asking ? "danger" : "secondary"}
            aria-label={asking ? undefined : `Sign out ${name}`}
            onClick={() => (asking ? onSignOut().catch((e) => setError(message(e))) : setAsking(true))}
          >
            {asking ? `Sign out ${name}` : "Sign out"}
          </Button>
        </div>
      )}
    </div>
  );
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="settings-item server-fact">
      <span className="settings-label">{label}</span>
      <span className="settings-status">{children}</span>
    </div>
  );
}

const ENGINE_STATES: Record<Engine["availability"], string> = {
  ready: "ready",
  idle: "asleep until it is needed",
  loading: "starting",
  unreachable: "not running",
  error: "has a problem",
};

function engineText(engines: Engine[] | null): string {
  if (!engines) return "no answer from Kotoba";
  return engines.map((e) => `${e.display_name}: ${ENGINE_STATES[e.availability]}`).join(", ") || "none";
}

function Logs({ phones }: { phones: ServerStatus["phones"] }) {
  const [shown, setShown] = useState<"activity" | ServerLog>("activity");
  const [text, setText] = useState<string | null>(null);
  const names = JSON.stringify(phones.map((p) => [p.id, p.name]));

  const load = useCallback(async () => {
    if (shown !== "activity") return (await server.log(shown)).text || "Nothing yet.";
    const known = new Map<string, string>(JSON.parse(names));
    const lines = (await server.activity()).flatMap((e) => {
      const what = describeEvent(e, (id) => known.get(id) ?? "A phone");
      return what ? [`${new Date(e.at).toLocaleString()}  ${what}`] : [];
    });
    return lines.join("\n") || "Nothing yet.";
  }, [shown, names]);

  useEffect(() => {
    let current = true;
    load().then((t) => current && setText(t), (e) => current && setText(message(e)));
    return () => {
      current = false;
    };
  }, [load]);

  return (
    <SettingsGroup title="Logs">
      <div className="settings-backup">
        <div className="settings-backup-actions">
          <SegmentedControl
            kind="tabs"
            label="Log"
            value={shown}
            onChange={(v) => {
              setText(null);
              setShown(v);
            }}
            options={[["activity", "Activity"], ["api", "Kotoba"], ["engine", "Speech engine"]]}
          />
          <Button onClick={() => void load().then(setText, (e) => setText(message(e)))}>Refresh</Button>
        </div>
        {/* A log's newest line is the last one; the activity list's is the first. */}
        <pre
          key={shown}
          className="server-log"
          tabIndex={0}
          aria-label="Log"
          ref={(el) => {
            if (el && shown !== "activity") el.scrollTop = el.scrollHeight;
          }}
        >
          {text ?? "Loading…"}
        </pre>
      </div>
    </SettingsGroup>
  );
}

/** Always-on server only: Settings > Server. */
export function ServerSetting() {
  const [status, setStatus] = useState<ServerStatus | null>(null);
  const [browsers, setBrowsers] = useState<ServerBrowser[]>([]);
  const [engines, setEngines] = useState<Engine[] | null>(null);
  const [gpu, setGpu] = useState<GpuStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [changing, setChanging] = useState(false);
  const [changed, setChanged] = useState(false);

  const refresh = useCallback(async () => {
    try {
      const [s, b] = await Promise.all([server.status(), server.browsers()]);
      setStatus(s);
      setBrowsers(b);
      setError(null);
    } catch (e) {
      setError(message(e));
    }
    // From the api, which can be restarting while the server answers.
    api.listEngines().then(setEngines, () => setEngines(null));
    api.getGpuStatus().then(setGpu, () => setGpu(null));
  }, []);

  useEffect(() => {
    void refresh();
    const timer = setInterval(() => void refresh(), REFRESH_MS);
    return () => clearInterval(timer);
  }, [refresh]);

  const problem = error && <ErrorText as="div" className="settings-error">{error}</ErrorText>;
  if (!status) return problem || <p className="settings-loading">Loading…</p>;
  const now = Date.now();
  const { disk, memory, processor } = status;
  return (
    <>
      {problem}
      <SettingsGroup title="Connect">
        <div className="settings-item server-connect">
          <div className="settings-item-text">
            <p className="settings-label">In a browser</p>
            {status.web.map((url) => <Hint key={url} className="settings-desc"><a href={url}>{url}</a></Hint>)}
            <p className="settings-label">In the phone app</p>
            <Hint className="settings-desc">
              Choose &ldquo;Connect to a computer or server&rdquo;. Tap this server, or scan the code. By hand:{" "}
              {status.phone?.addresses.join(" or ") ?? "no address found"}
            </Hint>
          </div>
          {status.phone && <img className="phone-qr" src={status.phone.qr} width={132} height={132} alt="QR code to scan with the Kotoba phone app" />}
        </div>
      </SettingsGroup>

      <SettingsGroup title="Phones">
        {status.phones.length === 0 && <p className="settings-loading">No phones signed in yet.</p>}
        {status.phones.map((p) => (
          <SignedIn
            key={p.id}
            name={p.name}
            connected={p.connected}
            detail={`${p.connected ? "Connected" : `Last seen ${relativeTime(p.lastSeenAt, now)}`}${p.ip ? `, ${p.ip}` : ""}`}
            onSignOut={() => server.signOutPhone(p.id).then(refresh)}
          />
        ))}
      </SettingsGroup>

      <SettingsGroup title="Browsers">
        {browsers.map((b) => (
          <SignedIn
            key={b.id}
            name={b.name}
            detail={`${b.current ? "This browser" : `Last used ${relativeTime(b.lastSeenAt, now)}`}${b.ip ? `, ${b.ip}` : ""}`}
            onSignOut={b.current ? undefined : () => server.signOutBrowser(b.id).then(refresh)}
          />
        ))}
        <SettingItem label="Sign out here" description="This browser asks for the password again.">
          <Button onClick={() => void server.signOut().then(() => window.location.reload(), (e) => setError(message(e)))}>Sign out</Button>
        </SettingItem>
      </SettingsGroup>

      <SettingsGroup title="Password">
        <SettingItem
          label="Change the password"
          description="Signs out every other browser. Phones stay signed in; sign out a lost one above."
          status={changed ? { id: "server-password-changed", text: "The password is changed." } : undefined}
        >
          <Button onClick={() => { setChanged(false); setChanging(!changing); }}>{changing ? "Cancel" : "Change…"}</Button>
        </SettingItem>
        {changing && <ChangePassword onChanged={() => { setChanging(false); setChanged(true); void refresh(); }} />}
      </SettingsGroup>

      <SettingsGroup title="Status">
        <Fact label="Version">Kotoba {status.version}, running since {new Date(status.startedAt).toLocaleString()}</Fact>
        <Fact label="Speech engines">{engineText(engines)}</Fact>
        <Fact label="Graphics card">
          {gpu?.available && gpu.total_mb != null && gpu.used_mb != null
            ? `${formatMemory(gpu.used_mb)} of ${formatMemory(gpu.total_mb)} in use`
            : "not used"}
        </Fact>
        <Fact label="Disk">{formatBytes(disk.free)} free of {formatBytes(disk.total)}</Fact>
        <Fact label="Memory">{formatBytes(memory.free)} free of {formatBytes(memory.total)}</Fact>
        <Fact label="Processor">{Math.min(100, Math.round((processor.load / processor.cores) * 100))}% busy, {processor.cores} threads</Fact>
      </SettingsGroup>

      <Logs phones={status.phones} />
    </>
  );
}
