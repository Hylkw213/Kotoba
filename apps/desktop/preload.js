// Bridge for splash.html only -- see main.js: the window that loads the
// real Kotoba app (http://127.0.0.1:8000) is a separate BrowserWindow with
// no preload at all, so the served web app never sees this API or Node/
// Electron internals, regardless of contextIsolation.
//
// Kept deliberately tiny: status updates flow in, a handful of user actions
// (retry / start-docker / quit / copy) flow out. Nothing else is exposed.
const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("kotoba", {
  onStatus: (callback) => {
    ipcRenderer.on("kotoba:status", (_event, payload) => callback(payload));
  },
  action: (id, payload) => ipcRenderer.send("kotoba:action", id, payload),
});
