// Bridge for the loaded Kotoba web app (http://127.0.0.1:8000) only --
// deliberately a separate file from preload.js (splash's bridge), so the
// app never gets splash's retry/quit/status API and splash never gets a
// filesystem-touching dialog call. Exposes exactly one thing: a native
// folder picker for Settings -> "Library folder path".
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("kotobaDesktop", {
  // Resolves to an absolute path, or null if the user cancelled (or the
  // main process rejected the choice -- see main.js's handler).
  pickFolder: (defaultPath) => ipcRenderer.invoke("kotoba:pick-folder", defaultPath),
});
