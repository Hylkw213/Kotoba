/** The always-on server (issue #166), whose web interface this page is then:
 * apps/desktop/src/server/. It says so in a <meta> in index.html, which the
 * desktop app and a development server don't have. */
import { request } from "../api/client";
import type { BackupBridge, ChosenBackup, UpdatesBridge, UpdatesState } from "./desktop";

export type ServerState = "setup" | "signin" | "app";

const meta = () => document.querySelector<HTMLMetaElement>('meta[name="kotoba-server"]');

/** What this browser may see: choose the password, sign in, or the app.
 * Null when this page isn't an always-on server's. */
export function serverState(): ServerState | null {
  return (meta()?.content as ServerState | undefined) ?? null;
}

export const serverName = (): string => meta()?.dataset.name || "Kotoba";

export interface ServerPhone {
  id: string;
  name: string;
  connected: boolean;
  /** Epoch milliseconds. */
  lastSeenAt: number | null;
  ip: string | null;
}

export interface ServerBrowser {
  id: string;
  name: string;
  lastSeenAt: number;
  ip: string | null;
  /** This one. */
  current: boolean;
}

export interface ServerStatus {
  name: string;
  version: string;
  startedAt: number;
  /** Where browsers reach it. */
  web: string[];
  /** Where phones do, and a QR code (a PNG data URL) with the first. */
  phone: { addresses: string[]; qr: string } | null;
  disk: { total: number; free: number };
  memory: { total: number; free: number };
  processor: { cores: number; load: number };
  phones: ServerPhone[];
}

/** One line of the activity list; what else is in it depends on `type`. */
export interface ServerEvent {
  at: string;
  type: string;
  [key: string]: unknown;
}

export interface ServerBackupFile {
  name: string;
  bytes: number;
  at: number;
  nightly: boolean;
}

export interface ServerBackups {
  on: boolean;
  /** 0-23, in `timeZone`. */
  hour: number;
  keep: number;
  timeZone: string;
  lastAt: number | null;
  /** Why the last nightly one failed. */
  error: string | null;
  files: ServerBackupFile[];
}

export type ServerLog = "api" | "engine";

const send = <T>(method: string, path: string, body?: unknown) =>
  request<T>(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}) });
const timeZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone;
const at = (route: string, name: string) => `/server/${route}/${encodeURIComponent(name)}`;

export const server = {
  setUp: (code: string, password: string) => send<void>("POST", "/server/setup", { code, password, timeZone: timeZone() }),
  signIn: (password: string) => send<void>("POST", "/server/signin", { password, timeZone: timeZone() }),
  signOut: () => send<void>("POST", "/server/signout"),
  changePassword: (current: string, password: string) => send<void>("POST", "/server/password", { current, password }),
  status: () => request<ServerStatus>("/server/status"),
  browsers: () => request<ServerBrowser[]>("/server/browsers"),
  signOutBrowser: (id: string) => send<void>("DELETE", at("browsers", id)),
  signOutPhone: (id: string) => send<void>("DELETE", at("phones", id)),
  activity: () => request<ServerEvent[]>("/server/activity"),
  log: (which: ServerLog) => request<{ text: string }>(at("logs", which)),

  backups: () => request<ServerBackups>("/server/backups"),
  setBackups: (patch: Partial<Pick<ServerBackups, "on" | "hour" | "keep">>) =>
    send<ServerBackups>("PUT", "/server/backups", { ...patch, timeZone: timeZone() }),
  backUp: (options: Parameters<BackupBridge["create"]>[0]) => send<void>("POST", "/server/backups", options),
  addBackup: (file: File) => request<{ name: string }>(`/server/backups/add?name=${encodeURIComponent(file.name)}`, { method: "POST", body: file }),
  backupUrl: (name: string) => at("backups", name),
  deleteBackup: (name: string) => send<void>("DELETE", at("backups", name)),
  backupContents: (name: string) => request<ChosenBackup>(at("backup-contents", name)),
  restore: (name: string) => send<void>("POST", at("restore", name)),
  restart: () => send<void>("POST", "/server/restart"),
};

/** The same updates as the desktop app's, asked of the server. It never
 * installs one: whoever runs the server does. */
export const serverUpdates: UpdatesBridge = {
  get: () => request<UpdatesState>("/server/updates"),
  check: () => send<UpdatesState>("POST", "/server/updates/check"),
  setWeekly: (on) => send<UpdatesState>("POST", "/server/updates/weekly", { on }),
  skip: (version) => send<UpdatesState>("POST", "/server/updates/skip", { version }),
  onFound: () => () => {},
};
