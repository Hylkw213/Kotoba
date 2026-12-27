import * as api from "../api/client";
import type { SettingsUpdate } from "../api/types";
import { useReaderStore } from "../store/reader";

/** Saves the library folder and imports its books right away ("" clears the
 * folder). The import is best effort: if it fails the folder is still saved,
 * and Settings' "Rescan now" retries. `findingBooks` is on meanwhile, so an
 * empty library doesn't say there are no books while it is still looking. */
export async function saveLibraryFolder(
  path: string,
  store: { saveSettings: (update: SettingsUpdate) => Promise<void>; loadLibrary: () => Promise<void> },
): Promise<void> {
  useReaderStore.setState({ findingBooks: path !== "" });
  try {
    await store.saveSettings({ library_folder_path: path });
    if (path === "") return;
    try {
      await api.syncLibrary();
    } catch {
      // see above
    }
    await store.loadLibrary();
  } finally {
    useReaderStore.setState({ findingBooks: false });
  }
}
