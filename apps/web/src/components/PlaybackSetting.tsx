import { useState } from "react";
import { getDesktopBridge } from "../lib/desktop";
import { loadStoredScreenOverlay, storeScreenOverlay } from "../lib/screenOverlay";
import type { SettingsSaver } from "../lib/useSettingsSaver";
import { formatSpeedValue, speedSteps } from "../player/constants";
import { SKIP_INTERVAL_OPTIONS, skipBackS, skipForwardS } from "../player/skipIntervals";
import { SettingItem, SettingsGroup } from "./settingsUi";
import { Select, Switch } from "../ui";

/** The full player range, which is what `default_speed` accepts. */
const SPEED_OPTIONS = speedSteps();

/** Settings > Playback: what the player does. */
export function PlaybackSetting({ saver: { settings, save, errorFor } }: { saver: SettingsSaver }) {
  const [overlayOn, setOverlayOn] = useState(loadStoredScreenOverlay);
  const skips = [
    { field: "skip_back_s", id: "settings-skip-back", label: "Skip back", key: "J", value: skipBackS(settings) },
    { field: "skip_forward_s", id: "settings-skip-forward", label: "Skip forward", key: "L", value: skipForwardS(settings) },
  ] as const;

  return (
    <>
      <SettingsGroup>
        <SettingItem
          label="Default speed"
          description="For new books. Change a book's own speed from the player bar."
          htmlFor="settings-default-speed"
          error={errorFor("default_speed")}
        >
          <Select size="sm"
            id="settings-default-speed"
            value={formatSpeedValue(settings.default_speed)}
            onChange={(e) => save({ default_speed: Number(e.target.value) })}
          >
            {SPEED_OPTIONS.map((s) => (
              <option key={s} value={formatSpeedValue(s)}>
                {formatSpeedValue(s)}×
              </option>
            ))}
          </Select>
        </SettingItem>
      </SettingsGroup>

      <SettingsGroup title="Moving around" note="Used by the phone too.">
        {skips.map(({ field, id, label, key, value }) => (
          <SettingItem
            key={field}
            label={label}
            description={`How far the button and the ${key} key jump.`}
            htmlFor={id}
            error={errorFor(field)}
          >
            <Select size="sm" id={id} value={value} onChange={(e) => save({ [field]: Number(e.target.value) })}>
              {SKIP_INTERVAL_OPTIONS.map((s) => (
                <option key={s} value={s}>
                  {s} seconds
                </option>
              ))}
            </Select>
          </SettingItem>
        ))}
        <SettingItem
          label="Rewind a little when resuming"
          description="Goes back 3 to 20 seconds after a pause, further the longer you were away. Moving the spot yourself skips it."
          htmlFor="settings-auto-rewind"
          error={errorFor("auto_rewind")}
        >
          <Switch
            id="settings-auto-rewind"
            checked={settings.auto_rewind ?? true}
            onChange={(v) => save({ auto_rewind: v })}
          />
        </SettingItem>
      </SettingsGroup>

      {getDesktopBridge()?.setOverlay && (
        <SettingsGroup title="On screen">
          <SettingItem
            label="Show text overlay on screen"
            description="Shows the sentence being read at the top of your screen, over other apps. Needs the Omarchy plugin (scripts/install-omarchy-overlay.sh)."
            htmlFor="settings-screen-overlay"
          >
            <Switch
              id="settings-screen-overlay"
              checked={overlayOn}
              onChange={(v) => {
                setOverlayOn(v);
                storeScreenOverlay(v);
              }}
            />
          </SettingItem>
        </SettingsGroup>
      )}
    </>
  );
}
