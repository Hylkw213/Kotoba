import { languageVoiceRows } from "../lib/language";
import type { SettingsSaver } from "../lib/useSettingsSaver";
import { useModelsStore } from "../store/models";
import { useReaderStore } from "../store/reader";
import { SettingItem, SettingsGroup } from "./settingsUi";
import { VoiceModelsSetting } from "./VoiceModelsSetting";
import { Button, ErrorText, Select, Switch } from "../ui";

/** Settings > Voices: what new books are read with, and the voices and
 * voice models on this computer. The voice picker is a
 * modal of its own, which `SettingsDialog` opens over itself. */
export function VoicesSetting({
  saver: { settings, save, errorFor },
  onChooseVoice,
}: {
  saver: SettingsSaver;
  onChooseVoice: () => void;
}) {
  const engines = useReaderStore((s) => s.engines);
  const hasModels = useModelsStore((s) => s.models.some((m) => m.optional));

  const engineId = settings.default_engine_id;
  const voiceId = settings.default_voice_id;
  const engine = engines.find((e) => e.id === engineId);
  const voice = engine?.voices.find((v) => v.id === voiceId);
  const preferred = settings.preferred_voices ?? {};
  const languages = engine ? languageVoiceRows(engine, voiceId, preferred[engine.id]) : [];

  function setLanguageVoice(language: string, id: string): void {
    if (!engine) return;
    const forEngine = { ...preferred[engine.id] };
    if (id) forEngine[language] = id;
    else delete forEngine[language];
    save({ preferred_voices: { ...preferred, [engine.id]: forEngine } });
  }

  return (
    <>
      <SettingsGroup>
        <SettingItem
          label="Default voice"
          description="New books start with this voice. Change a book's own voice from the player bar."
          error={errorFor("default_voice_id")}
        >
          <Button className="settings-voice-button" onClick={onChooseVoice}>
            {engine?.display_name ?? engineId} · {voice?.name ?? voiceId}
          </Button>
        </SettingItem>
        <SettingItem
          label="Keep earlier parts when changing voice"
          description="What you've already heard of a book stays in the voice you heard it in. Off, a new voice is for the whole book."
          htmlFor="settings-keep-earlier-voices"
          error={errorFor("keep_earlier_voices")}
        >
          <Switch
            id="settings-keep-earlier-voices"
            checked={settings.keep_earlier_voices ?? true}
            onChange={(v) => save({ keep_earlier_voices: v })}
          />
        </SettingItem>
      </SettingsGroup>

      {hasModels && (
        <SettingsGroup title="Voice models" id="settings-voice-models">
          <VoiceModelsSetting />
        </SettingsGroup>
      )}

      {languages.length > 0 && (
        <SettingsGroup title="Other languages" note="The voice a new book gets when it's in another language.">
          {languages.map((row) => {
            const id = `settings-language-voice-${row.language}`;
            return (
              <SettingItem
                key={row.language}
                label={row.label}
                description={
                  row.voices.length === 0
                    ? "No voice installed yet: one is downloaded when a book needs it."
                    : undefined
                }
                htmlFor={id}
              >
                <Select size="sm"
                  id={id}
                  value={(engine && preferred[engine.id]?.[row.language]) ?? ""}
                  onChange={(e) => setLanguageVoice(row.language, e.target.value)}
                >
                  <option value="">Automatic</option>
                  {row.voices.map((v) => (
                    <option key={v.id} value={v.id}>
                      {v.name}
                    </option>
                  ))}
                </Select>
              </SettingItem>
            );
          })}
          {errorFor("preferred_voices") && (
            <ErrorText as="div" className="settings-error">
              {errorFor("preferred_voices")}
            </ErrorText>
          )}
        </SettingsGroup>
      )}
    </>
  );
}
