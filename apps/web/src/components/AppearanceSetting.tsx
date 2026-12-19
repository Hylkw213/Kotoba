import { useEffect, useState } from "react";
import type { ThemeBridge, ThemeChoice } from "../lib/desktop";
import { Segmented } from "./Segmented";
import { SettingItem, SettingsGroup } from "./SettingsDialog";

/** Desktop only: light or dark regardless of the system. The main process
 * sets Electron's `nativeTheme.themeSource`, which is what
 * `prefers-color-scheme` follows, so no style here knows about it. A
 * browser has no such switch: there Kotoba follows the browser. */
export function AppearanceSetting({ bridge }: { bridge: ThemeBridge }) {
  const [theme, setTheme] = useState<ThemeChoice | null>(null);
  const [error, setError] = useState<string | null>(null);
  const fail = (e: unknown) => setError(e instanceof Error ? e.message : String(e));

  useEffect(() => {
    let cancelled = false;
    bridge.get().then(
      (t) => !cancelled && setTheme(t),
      (e: unknown) => !cancelled && fail(e),
    );
    return () => {
      cancelled = true;
    };
  }, [bridge]);

  async function choose(next: ThemeChoice) {
    setError(null);
    try {
      setTheme(await bridge.set(next));
    } catch (e) {
      fail(e);
    }
  }

  return (
    <SettingsGroup>
      <SettingItem label="Theme" description="System follows your computer's light or dark setting.">
        {theme && (
          <Segmented
            label="Theme"
            name="settings-theme"
            value={theme}
            options={[
              ["system", "System"],
              ["light", "Light"],
              ["dark", "Dark"],
            ]}
            onChange={(t) => void choose(t)}
          />
        )}
      </SettingItem>
      {error && (
        <div className="settings-error" role="alert">
          {error}
        </div>
      )}
    </SettingsGroup>
  );
}
