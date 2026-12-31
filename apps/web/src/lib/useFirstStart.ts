import { useEffect, useRef } from "react";
import * as api from "../api/client";
import { isOpening, isReloading, isVoiceComing, pickFolder, store, stored, useSetupStore } from "../store/setup";
import { useReaderStore } from "../store/reader";
import { getDesktopBridge } from "./desktop";
import { saveLibraryFolder } from "./libraryFolder";

/** Until a new user's voice model has been fetched. */
const VOICE_KEY = "kotoba.fetchVoice";

/** A new install in the desktop app: saves the books folder that was picked
 * before there was an api to save it with, and has the voice model fetched (a
 * few hundred MB) as soon as there is something to fetch it with, instead of
 * at the first press of play. The library page asks for the folder
 * (`FirstBooks`). */
export function useFirstStart(): void {
  const opening = useSetupStore((s) => isOpening(s.status) || isReloading(s.status));
  const noVoice = useSetupStore((s) => isOpening(s.status) || isReloading(s.status) || isVoiceComing(s.status));
  // The folder dialog can still be open when the api is there.
  const picked = useSetupStore((s) => s.folder);
  const asked = useRef(false);
  useEffect(() => {
    if (!getDesktopBridge() || opening || (asked.current && !picked)) return;
    asked.current = true;
    void firstStart();
  }, [opening, picked]);
  useEffect(() => {
    if (getDesktopBridge() && !noVoice) fetchVoice();
  }, [noVoice]);
}

let starting = false;
let fetching = false;

async function firstStart(): Promise<void> {
  if (starting) return; // it waits for the api, and sees a folder picked meanwhile
  starting = true;
  let failed = false;
  try {
    do failed = !(await saveFirstFolder());
    while (!failed && useSetupStore.getState().folder);
  } finally {
    starting = false;
  }
}

/** False when there is no api yet. */
async function saveFirstFolder(): Promise<boolean> {
  let isNew: boolean;
  try {
    const [settings, documents] = await Promise.all([api.getSettings(), api.listDocuments()]);
    isNew = !settings.library_folder_path && documents.length === 0;
  } catch {
    return false; // again on the next load
  }
  const picked = useSetupStore.getState().folder;
  if (!isNew) {
    if (picked) pickFolder(null);
    return true;
  }
  store(VOICE_KEY, "1");
  fetchVoice();
  if (!picked) return true;
  const { saveSettings, loadLibrary } = useReaderStore.getState();
  try {
    await saveLibraryFolder(picked, { saveSettings, loadLibrary });
    pickFolder(null);
  } catch (err) {
    pickFolder(null);
    useSetupStore.setState({ folderRefused: err instanceof Error ? err.message : String(err) });
  }
  return true;
}

function fetchVoice(): void {
  const { status } = useSetupStore.getState();
  if (fetching || !stored(VOICE_KEY) || isOpening(status) || isVoiceComing(status)) return;
  fetching = true;
  api
    .preloadEngine("kokoro")
    .then(
      () => store(VOICE_KEY, null),
      () => {}, // else the first play fetches it
    )
    .finally(() => (fetching = false));
}
