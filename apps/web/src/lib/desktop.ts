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
