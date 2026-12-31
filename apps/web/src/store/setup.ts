import { create } from "zustand";
import { getDesktopBridge, type SetupStatus } from "../lib/desktop";

const FOLDER_KEY = "kotoba.firstFolder";

export function stored(key: string): string | null {
  try {
    return localStorage.getItem(key);
  } catch {
    return null;
  }
}

export function store(key: string, value: string | null): void {
  try {
    if (value) localStorage.setItem(key, value);
    else localStorage.removeItem(key);
  } catch {
    // no storage: it is asked again
  }
}

interface SetupState {
  /** What the desktop app says; null until it does, and in a browser. */
  status: SetupStatus | null;
  /** The notices closed with the cross. On a page it would come back with
   * the next one opened. */
  hidden: ReadonlySet<string>;
  hide: (notice: string) => void;
  /** The books folder a new user picked, until it is saved: there may be no
   * api yet to save it with, also when Kotoba is closed halfway. */
  folder: string | null;
  /** Why it couldn't be used. */
  folderRefused: string | null;
}

/** Getting Kotoba ready after an install or an update (ADR 58). */
export const useSetupStore = create<SetupState>((set) => ({
  status: null,
  hidden: new Set(),
  hide: (notice) => set((s) => ({ hidden: new Set(s.hidden).add(notice) })),
  folder: stored(FOLDER_KEY),
  folderRefused: null,
}));

export function pickFolder(folder: string | null): void {
  store(FOLDER_KEY, folder);
  useSetupStore.setState({ folder, folderRefused: null });
}

/** Keeps `status` up to date. Returns the way to stop. */
export function followSetup(): () => void {
  const bridge = getDesktopBridge()?.setup;
  if (!bridge) return () => {};
  let live = true;
  let heard = false;
  const apply = (status: SetupStatus) => {
    if (live) useSetupStore.setState({ status });
  };
  const off = bridge.onStatus((status) => {
    heard = true;
    apply(status);
  });
  bridge.get().then(
    (status) => {
      if (!heard) apply(status);
    },
    () => {},
  );
  return () => {
    live = false;
    off();
  };
}

/** No book can be opened yet. */
export const isOpening = (s: SetupStatus | null): boolean => s != null && s.phase !== "ready" && s.stage !== "voice";

/** Done with the popup over it (Windows): the desktop loads the page again in a
 * moment, so nothing should be started on this one. */
export const isReloading = (s: SetupStatus | null): boolean => s?.phase === "ready" && s.fraction != null;

/** The voice isn't there yet; books can be read. */
export const isVoiceComing = (s: SetupStatus | null): boolean => s != null && s.phase !== "ready" && s.stage === "voice";

export const setupPercent = (s: SetupStatus | null): number | null =>
  typeof s?.fraction === "number" ? Math.floor(Math.max(0, Math.min(1, s.fraction)) * 100) : null;
