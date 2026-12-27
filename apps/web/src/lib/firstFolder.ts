/** The books folder picked while setup was still downloading: there is no api
 * yet to save it with, so it waits here (also when Kotoba is closed halfway)
 * until `WelcomeDialog` finds the api up. */
const KEY = "kotoba.firstFolder";

export function firstFolder(): string | null {
  try {
    return localStorage.getItem(KEY);
  } catch {
    return null;
  }
}

export function setFirstFolder(path: string | null): void {
  try {
    if (path) localStorage.setItem(KEY, path);
    else localStorage.removeItem(KEY);
  } catch {
    // no storage: it is asked again once the api is up
  }
}
