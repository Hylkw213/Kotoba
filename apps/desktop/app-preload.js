// Bridge for the loaded Kotoba web app (kotoba://app) only --
// deliberately a separate file from preload.js (splash's bridge), so the
// app never gets splash's retry/quit/status API and splash never gets a
// filesystem-touching dialog call. Exposes only: a native
// folder picker for Settings -> "Library folder path", the speech-engine
// device choice (Settings -> Engines), a one-way
// setOverlay for the opt-in screen overlay (src/overlay.js), the phone
// companion controls (src/phone/, ADR 0032), and what is
// downloaded after an install or an update (main.js sendSetup).
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("kotobaDesktop", {
  // Resolves to an absolute path, or null if the user cancelled (or the
  // main process rejected the choice -- see main.js's handler).
  pickFolder: (defaultPath) => ipcRenderer.invoke("kotoba:pick-folder", defaultPath),
  // The same for a place to keep audio (Storage), which can be on any drive.
  pickStorageFolder: () => ipcRenderer.invoke("kotoba:pick-storage-folder"),
  // First start: makes ~/Kotoba Books for someone without a books folder and
  // resolves to its path.
  makeBooksFolder: () => ipcRenderer.invoke("kotoba:make-books-folder"),
  // Opens the app's log folder in the system file manager (no path is
  // passed; the main process knows the directory). Resolves "" or an error.
  openLogFolder: () => ipcRenderer.invoke("kotoba:open-logs"),
  // The same for the library folder saved in Settings.
  openLibraryFolder: () => ipcRenderer.invoke("kotoba:open-library"),
  // "Open with > Kotoba": take() -> {docId, changed}, once: the book to show
  // (or null), and whether the library has new books. onChanged(cb): there
  // is something to take; returns an unsubscribe function.
  openedFiles: {
    take: () => ipcRenderer.invoke("kotoba:opened-files:take"),
    onChanged: (cb) => {
      const handler = () => cb();
      ipcRenderer.on("kotoba:opened-files:changed", handler);
      return () => ipcRenderer.removeListener("kotoba:opened-files:changed", handler);
    },
  },
  // {visible, text, title}; fire and forget, validated in the main process.
  setOverlay: (state) => ipcRenderer.send("kotoba:overlay", state),
  // Settings -> "Speech engine runs on": get() -> {choice, active, overridden,
  // choices, hardware}; set(choice) saves it for the next start; restart()
  // relaunches the app so it takes effect.
  compute: {
    get: () => ipcRenderer.invoke("kotoba:compute:get"),
    set: (choice) => ipcRenderer.invoke("kotoba:compute:set", choice),
    restart: () => ipcRenderer.invoke("kotoba:compute:restart"),
    // The graphics card's runtime, installed while Kotoba runs on the CPU
    // (src/gpusetup.js): get().gpu, and onGpu(cb) as it changes (returns an
    // unsubscribe function).
    startGpu: () => ipcRenderer.invoke("kotoba:compute:startGpu"),
    laterGpu: () => ipcRenderer.invoke("kotoba:compute:laterGpu"),
    cancelGpu: () => ipcRenderer.invoke("kotoba:compute:cancelGpu"),
    onGpu: (cb) => {
      const handler = (_event, state) => cb(state);
      ipcRenderer.on("kotoba:compute:gpu", handler);
      return () => ipcRenderer.removeListener("kotoba:compute:gpu", handler);
    },
  },
  // Settings -> "Appearance" (src/theme.js): get() and set("system" |
  // "light" | "dark") -> the choice; it applies at once.
  theme: {
    get: () => ipcRenderer.invoke("kotoba:theme:get"),
    set: (choice) => ipcRenderer.invoke("kotoba:theme:set", choice),
  },
  // Settings -> "Updates" (src/updates.js): get() and setWeekly(on) -> the
  // state, without any network use; check() asks GitHub and resolves to the
  // state or {error}; onFound(cb) (a weekly check found a new version)
  // returns an unsubscribe function.
  updates: {
    get: () => ipcRenderer.invoke("kotoba:updates:get"),
    check: () => ipcRenderer.invoke("kotoba:updates:check"),
    setWeekly: (on) => ipcRenderer.invoke("kotoba:updates:setWeekly", on),
    // "Skip this version": no notice or mark for it; null takes it back.
    skip: (version) => ipcRenderer.invoke("kotoba:updates:skip", version),
    // "Show test builds" (#321, off by default): the nightly ones, in the check and the list.
    setTestBuilds: (on) => ipcRenderer.invoke("kotoba:updates:setTestBuilds", on),
    onFound: (cb) => {
      const handler = (_event, release) => cb(release);
      ipcRenderer.on("kotoba:updates:found", handler);
      return () => ipcRenderer.removeListener("kotoba:updates:found", handler);
    },
    // Installing (src/updateinstall.js, only on a click): install(version)
    // downloads and checks it, resolving to the install state or {error};
    // restart() starts the new version; onInstall(cb) gets the state as it
    // changes (progress) and returns an unsubscribe function.
    install: (version, confirm) => ipcRenderer.invoke("kotoba:updates:install", { version, confirm: confirm ?? null }),
    // Every version from 1.0 on (#320): { versions, librarySchema } or {error}.
    versions: () => ipcRenderer.invoke("kotoba:updates:versions"),
    cancelInstall: () => ipcRenderer.invoke("kotoba:updates:cancelInstall"),
    restart: () => ipcRenderer.invoke("kotoba:updates:restart"),
    onInstall: (cb) => {
      const handler = (_event, state) => cb(state);
      ipcRenderer.on("kotoba:updates:install", handler);
      return () => ipcRenderer.removeListener("kotoba:updates:install", handler);
    },
  },
  // Settings -> "Backup" (src/backup.js): each resolves to {value} or
  // {error}. create(options) and choose() open a native file dialog;
  // restore(libraryFolder) prepares the chosen backup, which takes effect
  // after restart(). Progress: GET /api/backup/status.
  backup: {
    create: (options) => ipcRenderer.invoke("kotoba:backup:create", options),
    choose: () => ipcRenderer.invoke("kotoba:backup:choose"),
    restore: (libraryFolder) => ipcRenderer.invoke("kotoba:backup:restore", libraryFolder),
    restart: () => ipcRenderer.invoke("kotoba:backup:restart"),
  },
  // After an install or an update (ADR 0058): get() -> the latest status
  // ({phase: "progress" | "error" | "ready", stage: "opening" | "voice", text,
  // fraction, detail, ...}); onStatus(cb) returns an unsubscribe function;
  // action(id) is retry/quit/copy (while books can be read: retry and copy).
  setup: {
    get: () => ipcRenderer.invoke("kotoba:setup:get"),
    onStatus: (cb) => {
      const handler = (_event, status) => cb(status);
      ipcRenderer.on("kotoba:setup:status", handler);
      return () => ipcRenderer.removeListener("kotoba:setup:status", handler);
    },
    action: (id, payload) => ipcRenderer.send("kotoba:setup:action", id, payload),
  },
  // The Phone panel: pairing, status, revoking, and "send to phone". The
  // service itself runs for the app's lifetime and dials out to phones (no
  // start/stop). onStatus returns an unsubscribe function.
  phone: {
    createPairing: () => ipcRenderer.invoke("kotoba:phone:createPairing"),
    cancelPairing: () => ipcRenderer.invoke("kotoba:phone:cancelPairing"),
    listDevices: () => ipcRenderer.invoke("kotoba:phone:listDevices"),
    revokeDevice: (id) => ipcRenderer.invoke("kotoba:phone:revokeDevice", id),
    status: () => ipcRenderer.invoke("kotoba:phone:status"),
    sendToPhone: (deviceId, exportId) => ipcRenderer.invoke("kotoba:phone:sendToPhone", { deviceId, exportId }),
    onStatus: (cb) => {
      const handler = (_event, evt) => cb(evt);
      ipcRenderer.on("kotoba:phone:status", handler);
      return () => ipcRenderer.removeListener("kotoba:phone:status", handler);
    },
  },
});
