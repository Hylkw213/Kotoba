/** Typed accessor for the optional `window.kotobaDesktop` bridge that the
 * Electron app's `apps/desktop/app-preload.js` exposes via
 * `contextBridge.exposeInMainWorld` -- present only when the web app is
 * loaded inside the desktop shell, `undefined` in a plain browser (which
 * has no way to reveal absolute filesystem paths, so `SettingsDialog`
 * falls back to its free-text "Library folder path" input there). See
 * `apps/desktop/app-preload.js` for the other side of this contract.
 */

export interface KotobaDesktopBridge {
  /** Opens a native "choose a folder" dialog seeded at `defaultPath`;
   * resolves to the chosen absolute path, or `null` if the user cancelled
   * (or the main process rejected the choice, e.g. outside the home
   * folder -- see `apps/desktop/main.js`'s handler). */
  pickFolder(defaultPath?: string): Promise<string | null>;
  /** The same for a place to keep audio, on any drive. Optional like the
   * others. */
  pickStorageFolder?(): Promise<string | null>;
  /** Makes a folder for the books of someone who has none, `Kotoba Books` in
   * the home folder (or uses it if it is there), and resolves to its path.
   * Optional like the others. */
  makeBooksFolder?(): Promise<string | null>;
  /** Shows/hides the on-screen text overlay (an Omarchy shell plugin, see
   * `integrations/omarchy/kotoba.overlay`). Optional so a newer web build
   * still runs inside an older desktop shell that lacks it. */
  setOverlay?(state: OverlayState): void;
  /** Opens the app's log folder in the system file manager. The main
   * process knows the directory; no path is passed. Resolves "" or an error
   * message. Optional like `setOverlay`. */
  openLogFolder?(): Promise<string>;
  /** The same for the library folder saved in Settings. */
  openLibraryFolder?(): Promise<string>;
  /** Files opened with Kotoba from the file manager. Optional like the
   * others. */
  openedFiles?: OpenedFilesBridge;
  /** Settings -> "Speech engine runs on". Optional so a newer web build
   * still runs inside an older desktop shell. */
  compute?: ComputeBridge;
  /** Settings -> General -> "Theme". Optional like the others. */
  theme?: ThemeBridge;
  /** Settings -> General -> "Updates". Optional like the others. */
  updates?: UpdatesBridge;
  /** Settings -> "Backup". Optional like the others. */
  backup?: BackupBridge;
  /** Phone-companion bridge (see docs/phone-companion-plan.md). Optional
   * so a newer web build still runs inside an older desktop shell. */
  phone?: PhoneBridge;
  /** What is downloaded after an install or an update (`SetupNotice`, and
   * `SetupDialog` when it stops the app). Optional like the others. */
  setup?: SetupBridge;
}

export interface OpenedFilesBridge {
  /** What happened since the last call: the book to show (or null), and
   * whether books were added to the library. */
  take(): Promise<{ docId: string | null; changed: boolean }>;
  /** There is something to take. Returns an unsubscribe function. */
  onChanged(cb: () => void): () => void;
}

/** One button the desktop offers on a setup error (retry, use-cpu, quit). */
export interface SetupButton {
  id: string;
  label: string;
}

/** How far getting Kotoba ready is, as `apps/desktop/main.js` reports it (ADR 58). */
export interface SetupStatus {
  phase: "progress" | "error" | "ready";
  /** "opening" (also when absent): no book can be opened yet. "voice": they
   * can, and the voice is being downloaded behind the window. */
  stage?: "opening" | "voice";
  /** Nothing in the app works until this is done (Windows). */
  blocking?: boolean;
  /** An error that is tried again without anyone asking. */
  retrying?: boolean;
  /** Programs Kotoba uses that aren't on this computer. Books open without
   * them. Can come with any phase. */
  programs?: { text: string; detail: string; command?: string };
  /** What's happening now, or the error's headline. */
  text?: string;
  /** 0..1 over the whole setup; null/absent when there's no telling. */
  fraction?: number | null;
  /** Second line: bytes, speed and time left, or uv's latest line. On an
   * error, the technical details. */
  detail?: string;
  /** Picking up an install an earlier launch didn't finish. */
  resumed?: boolean;
  /** Kotoba worked here before: an update needs new packages, or another
   * device was picked in Settings. Not a new user. */
  returning?: boolean;
  /** There is a library already, also one that a first start made which was
   * closed halfway. */
  library?: boolean;
  /** On an error: what happened and what to do, in plain words (shown),
   * and the technical details (folded under "Show details"). When set, they
   * take the place of `detail` (main.js's fail(), #244 and #253). */
  advice?: string;
  details?: string;
  /** On an error: a command to fix it, shown with a Copy button. */
  command?: string;
  buttons?: SetupButton[];
}

export interface SetupBridge {
  get(): Promise<SetupStatus>;
  /** Returns an unsubscribe function. */
  onStatus(cb: (status: SetupStatus) => void): () => void;
  /** "retry" | "use-cpu" | "quit", or "copy" with the text as payload. */
  action(id: string, payload?: string): void;
}

/** A Kotoba version newer than the running one. */
export interface AvailableUpdate {
  version: string;
  /** Its page on GitHub, with the downloads. */
  url: string;
  /** Plain text. */
  notes: string;
  /** A test build (X.Y.Z-dev.N), not a release. */
  testBuild?: boolean;
  /** The user skipped it: still offered here, but no notice or mark. */
  skipped?: boolean;
}

export interface UpdatesState {
  currentVersion: string;
  /** This copy is a test build (X.Y.Z-dev.N). */
  isTestBuild?: boolean;
  /** "Show test builds" (Settings > Updates > Advanced), off by default. */
  testBuilds?: boolean;
  /** The automatic check is on (off by default): weekly, or daily with test builds. */
  weekly: boolean;
  /** Epoch milliseconds of the last check that got an answer. */
  checkedAt: number | null;
  available: AvailableUpdate | null;
  /** Set when a package manager installed this copy and should update it. */
  packageManager: "aur" | null;
  /** Installing from inside the app (ADR 0047). Absent from an older desktop. */
  install?: InstallState | null;
}

/** One release in Settings > Updates > All versions (#320). */
export interface VersionEntry {
  version: string;
  url: string;
  notes: string;
  /** The library format its release.json gives, or null. */
  schema: number | null;
  /** How that format fits the library: "older" and "unknown" can only be forced. */
  fit: "same" | "newer" | "older" | "unknown";
  needsForce: boolean;
  installed: boolean;
  /** Only listed while "Show test builds" is on. */
  testBuild?: boolean;
}

export interface VersionList {
  /** Newest first. */
  versions: VersionEntry[];
  librarySchema: number | null;
}

/** How this copy was installed; only "appimage" and "nsis" install updates themselves. */
export type InstallKind = "appimage" | "nsis" | "aur" | "deb" | "pacman" | "tar.gz";

/** Where an in-app install is (`apps/desktop/src/updateinstall.js`). */
export interface InstallState {
  /** "backup": the library backup made before every install (#320). */
  phase: "idle" | "backup" | "downloading" | "ready" | "error";
  /** The version being (or that was) downloaded. */
  version: string | null;
  /** Bytes so far, of `total`. */
  received: number;
  total: number;
  error: string | null;
  /** "unwritable": the AppImage's folder can't be written to, so show the link. */
  code: string | null;
  kind: InstallKind | null;
  /** This install can update itself. */
  self: boolean;
}

export interface UpdatesBridge {
  /** No network use. */
  get(): Promise<UpdatesState>;
  /** Asks GitHub for the latest release. */
  check(): Promise<UpdatesState | { error: string }>;
  setWeekly(on: boolean): Promise<UpdatesState>;
  /** "Skip this version"; null takes it back. Optional: an older desktop has none. */
  skip?(version: string | null): Promise<UpdatesState>;
  /** Show test builds. Optional: an older desktop has none. */
  setTestBuilds?(on: boolean): Promise<UpdatesState>;
  /** A weekly check found a new version. Returns an unsubscribe function. */
  onFound(cb: (update: AvailableUpdate) => void): () => void;
  /** Download and check `version` (only on a click). Optional: an older desktop has none. */
  install?(version: string, confirm?: string | null): Promise<InstallState | { error: string }>;
  /** Every release from 1.0 on (#320). Asks GitHub. */
  versions?(): Promise<VersionList | { error: string }>;
  cancelInstall?(): Promise<InstallState>;
  /** Start the downloaded version (Windows: run its installer). */
  restart?(): Promise<boolean>;
  /** The install state as it changes. Returns an unsubscribe function. */
  onInstall?(cb: (state: InstallState) => void): () => void;
}

/** Where the speech engine runs: "auto" picks NVIDIA, then AMD, then CPU. */
export type ComputeChoice = "auto" | "cpu" | "rocm" | "cuda";

export interface ComputeInfo {
  /** The saved choice (used from the next start). */
  choice: ComputeChoice;
  /** What this launch actually runs on, or null if not detected yet. */
  active: string | null;
  /** The GPU flavor that was picked but not found, so `active` is "cpu". */
  fallbackFrom?: "cuda" | "rocm" | null;
  /** KOTOBA_FLAVOR is set, which beats the saved choice. */
  overridden: boolean;
  /** The choices this platform offers (Windows: auto and cpu). */
  choices: ComputeChoice[];
  /** Which GPU kinds were found on this computer. */
  hardware: { cuda: boolean; rocm: boolean };
  /** The graphics card Kotoba could use but doesn't yet, or null. */
  gpu?: GpuSetup | null;
}

/** Installing what a graphics card needs, while Kotoba runs on the CPU
 * (apps/desktop/src/gpusetup.js). */
export interface GpuSetup {
  /** "AMD" or "NVIDIA". */
  name: string;
  /** Roughly what it takes on disk. */
  gb: number;
  /** Not answered yet: say that it is possible. */
  offer: boolean;
  /** `ready`: used from the next start. */
  phase: "idle" | "downloading" | "ready" | "error";
  fraction?: number;
  detail?: string;
  error?: string;
  /** On an error: a command that fixes it. */
  command?: string;
}

/** The main process's answer: a value, or a message to show. */
export type BridgeResult<T> = { value: T; error?: undefined } | { error: string };

/** What `choose()` found in a backup (api: `BackupContents`). */
export interface ChosenBackup {
  /** The file's name, without its folder. */
  name: string;
  created_at: string;
  app_version: string;
  books: number;
  voices: number;
  audio: boolean;
  /** Its finished books come back ready; without it every book is read again. */
  with_text: boolean;
  library_files: number;
  had_library_folder: boolean;
  /** Where the library folder would go on this computer, or null. */
  library_folder: string | null;
  library_folder_exists: boolean;
}

/** The file paths stay in the main process; progress comes from
 * `GET /api/backup/status`. */
export interface BackupBridge {
  /** Asks where to save, then starts. false: cancelled in the dialog. */
  create(options: {
    audio: boolean;
    library: boolean;
    windowSettings: Record<string, string>;
  }): Promise<BridgeResult<boolean>>;
  /** Asks which file. null: cancelled in the dialog. */
  choose(): Promise<BridgeResult<ChosenBackup | null>>;
  /** Prepares the chosen backup; it replaces the library after restart(). */
  restore(libraryFolder: string | null): Promise<BridgeResult<boolean>>;
  restart(): Promise<BridgeResult<boolean>>;
}

export type ThemeChoice = "system" | "light" | "dark";

export interface ThemeBridge {
  get(): Promise<ThemeChoice>;
  /** Applies at once and is remembered; resolves to the choice now in use. */
  set(choice: ThemeChoice): Promise<ThemeChoice>;
}

export interface ComputeBridge {
  get(): Promise<ComputeInfo>;
  /** Saves the choice; it applies after restart(). */
  set(choice: ComputeChoice): Promise<boolean>;
  /** Relaunches the desktop app. */
  restart(): Promise<boolean>;
  /** Optional like the others in the bridge; there together. */
  startGpu?(): Promise<void>;
  /** "Not now": isn't offered again. */
  laterGpu?(): Promise<void>;
  cancelGpu?(): Promise<void>;
  /** `ComputeInfo.gpu` as it changes. Returns an unsubscribe function. */
  onGpu?(cb: (gpu: GpuSetup | null) => void): () => void;
}

export interface PhonePairing {
  uri: string;
  /** PNG data URL of the QR code. */
  qrDataUrl: string;
  /** Epoch milliseconds. */
  expiresAt: number;
}

/** A paired phone, as returned by `listDevices()` and the `paired` event. */
export interface PhoneDevice {
  id: string;
  name: string;
  /** Epoch milliseconds. */
  pairedAt: number;
  /** Epoch milliseconds, or null if never reached. */
  lastSeenAt: number | null;
  connected: boolean;
  lastIp?: string | null;
}

/** A paired phone's live status, as returned by `status()`. */
export interface PhoneDeviceStatus {
  id: string;
  name: string;
  connected: boolean;
  /** Epoch milliseconds, or null if never reached. */
  lastSeenAt: number | null;
  lastIp: string | null;
  /** Epoch milliseconds. */
  pairedAt: number;
}

export type PhoneStatusEvent =
  | { type: "connected"; deviceId: string }
  | { type: "disconnected"; deviceId: string }
  | { type: "paired"; device?: PhoneDevice }
  | { type: "searching"; active: boolean }
  | { type: "inbox"; deviceId: string; pending: number }
  | { type: "error"; code?: string; message?: string };

/** The desktop dials out to the phone (no start/stop: connections happen
 * whenever Kotoba runs and a phone is paired). */
export interface PhoneBridge {
  createPairing(): Promise<PhonePairing>;
  cancelPairing(): Promise<void> | void;
  listDevices(): Promise<PhoneDevice[]>;
  revokeDevice(id: string): Promise<boolean>;
  status(): Promise<{ devices: PhoneDeviceStatus[]; searching: boolean }>;
  /** Queues an export for the phone; delivered as soon as it is connected. */
  sendToPhone(deviceId: string, exportId: string): Promise<{ queued: true }>;
  /** Returns an unsubscribe function. */
  onStatus(cb: (event: PhoneStatusEvent) => void): () => void;
}

export interface OverlayState {
  visible: boolean;
  /** The sentence being read. */
  text: string;
  /** Short label, the document title. */
  title: string;
  /** The sentence before the current one ("" if none). */
  prev: string;
  /** Char offsets of the word being spoken within `text` ([start, end)),
   * or -1/-1 when unknown. */
  wordStart: number;
  wordEnd: number;
}

declare global {
  interface Window {
    kotobaDesktop?: KotobaDesktopBridge;
  }
}

/** `undefined` outside the desktop app -- callers branch on this to swap
 * the text input for a native folder-picker button. */
export function getDesktopBridge(): KotobaDesktopBridge | undefined {
  return window.kotobaDesktop;
}

/** The phone bridge, or `null` outside the desktop app (or in an older
 * shell without it) -- the Phone entry renders only when non-null. */
export function phoneBridge(): PhoneBridge | null {
  return window.kotobaDesktop?.phone ?? null;
}
