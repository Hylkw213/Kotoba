import { useCallback, useMemo, useRef, useState } from "react";
import type { Settings, SettingsUpdate } from "../api/types";
import { useReaderStore } from "../store/reader";

export interface SettingsSaver {
  /** The saved settings with the changes still on their way on top. */
  settings: Settings;
  save: (update: SettingsUpdate) => void;
  /** Why the last change to one of these fields failed, if it did. */
  errorFor: (...fields: (keyof SettingsUpdate)[]) => string | null;
}

/** Saves each change as it is made. The control shows the new value at once
 * and goes back to the saved one, with the reason, if saving fails. Changes
 * are sent one after another, so a slow answer can't undo a later change.
 * Null until the settings are loaded. */
export function useSettingsSaver(): SettingsSaver | null {
  const saved = useReaderStore((s) => s.settings);
  const saveSettings = useReaderStore((s) => s.saveSettings);
  const [pending, setPending] = useState<SettingsUpdate>({});
  const [errors, setErrors] = useState<Partial<Record<keyof SettingsUpdate, string>>>({});
  const queue = useRef<Promise<void>>(Promise.resolve());

  const save = useCallback(
    (update: SettingsUpdate) => {
      const fields = Object.keys(update) as (keyof SettingsUpdate)[];
      const without = <T extends object>(o: T, drop: (f: keyof SettingsUpdate) => boolean): T =>
        Object.fromEntries(
          Object.entries(o).filter(([k]) => !drop(k as keyof SettingsUpdate)),
        ) as T;

      setErrors((e) => without(e, (f) => fields.includes(f)));
      setPending((p) => ({ ...p, ...update }));
      queue.current = queue.current
        .then(() => saveSettings(update))
        .catch((err: unknown) => {
          const message = err instanceof Error ? err.message : String(err);
          setErrors((e) => ({ ...e, ...Object.fromEntries(fields.map((f) => [f, message])) }));
        })
        .then(() => {
          // A newer change to the same field stays on top until its own turn.
          setPending((p) => without(p, (f) => fields.includes(f) && p[f] === update[f]));
        });
    },
    [saveSettings],
  );

  return useMemo(
    () =>
      saved && {
        settings: { ...saved, ...pending } as Settings,
        save,
        errorFor: (...fields) => fields.map((f) => errors[f]).find(Boolean) ?? null,
      },
    [saved, pending, errors, save],
  );
}
