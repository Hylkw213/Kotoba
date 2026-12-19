import * as api from "../api/client";
import type { SettingsUpdate } from "../api/types";

/** Saves the library folder and imports its books right away ("" clears the
 * folder). The import is best effort: if it fails the folder is still saved,
 * and the Library page's "Rescan folder" retries. */
export async function saveLibraryFolder(
  path: string,
  store: { saveSettings: (update: SettingsUpdate) => Promise<void>; loadLibrary: () => Promise<void> },
): Promise<void> {
  await store.saveSettings({ library_folder_path: path });
  if (path === "") return;
  try {
    await api.syncLibrary();
  } catch {
    // see above
  }
  await store.loadLibrary();
}
