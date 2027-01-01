import { useEffect, useState } from "react";
import * as api from "../api/client";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import { useReaderStore } from "../store/reader";
import { Switch } from "../ui";
import { SettingItem } from "./settingsUi";

const ID = "settings-library-files";

/** Settings > Storage > Library folder: collections, book details and reading
 * settings are also files in the folder (ADR 61), and what is wrong with them. */
export function LibraryFilesSetting() {
  const folder = useReaderStore((s) => s.settings?.library_folder_path ?? null);
  const enabled = useReaderStore((s) => s.settings?.library_files ?? false);
  const saveSettings = useReaderStore((s) => s.saveSettings);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    if (!enabled || !folder) {
      setProblem(null);
      return;
    }
    let stale = false;
    const load = () =>
      api.getLibraryFiles().then(
        ({ problems }) => !stale && setProblem(problems.map((p) => `${p.file}: ${p.problem}`).join(" ") || null),
        () => {}, // what it said before still stands
      );
    void load();
    const sub = subscribeToEvents(globalEventsUrl(), { "library.files": () => void load() });
    return () => {
      stale = true;
      sub.close();
    };
  }, [enabled, folder]);

  async function toggle(on: boolean) {
    setBusy(true);
    setError(null);
    try {
      await saveSettings({ library_files: on });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <SettingItem
      label="Collections as files"
      description="Keeps your collections, book details and reading settings in a hidden folder, .kotoba, in your library folder. Claude Code can organise your books there, also from a sandbox. What is changed in those files changes in Kotoba."
      htmlFor={ID}
      status={folder ? undefined : { id: `${ID}-note`, text: "Choose a library folder first, under Library." }}
      error={error ?? problem}
    >
      <Switch id={ID} checked={enabled} disabled={busy || !folder} onChange={(v) => void toggle(v)} />
    </SettingItem>
  );
}
