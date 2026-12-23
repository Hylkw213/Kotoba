import { useCallback, useMemo, useState } from "react";
import type { Engine } from "../api/types";
import { chosenVoices, languageName, primaryLanguage, spokenLanguages, withChosenVoice } from "../lib/language";
import { isAvailable } from "../lib/voiceModels";
import type { SettingsSaver } from "../lib/useSettingsSaver";
import { useModelsStore, visibleEngines } from "../store/models";
import { useReaderStore } from "../store/reader";
import { SettingItem, SettingsGroup } from "./settingsUi";
import { VoiceChooser } from "./PrepareDialog";
import { Button, EmptyState, ErrorText, Menu, MenuItem, Modal, Switch, useDropdown } from "../ui";

/** Settings > Voices: what new books are read with. Voice models are
 * downloaded and removed where a voice is chosen (`VoiceChooser`), not
 * here. The voice picker is a modal of its own, which `SettingsDialog`
 * opens over itself. */
export function VoicesSetting({
  saver: { settings, save, errorFor },
  onChooseVoice,
}: {
  saver: SettingsSaver;
  onChooseVoice: () => void;
}) {
  const engines = useReaderStore((s) => s.engines);
  const models = useModelsStore((s) => s.models);

  const engineId = settings.default_engine_id;
  const voiceId = settings.default_voice_id;
  const engine = engines.find((e) => e.id === engineId);
  const voice = engine?.voices.find((v) => v.id === voiceId);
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

      <LanguageVoices
        engines={visibleEngines(engines, models)}
        defaultEngineId={engineId}
        saver={{ settings, save, errorFor }}
      />
    </>
  );
}

/** "Voice per language": every language is read with a fitting voice
 * automatically; this lists only the languages the user chose a voice for,
 * each a button that opens the voice menu, plus "Add language" (any
 * language the downloaded voice models speak, or the others this computer
 * can run would). Choosing a voice uses the
 * Prepare dialog's own menu (`VoiceChooser`). Stored as `preferred_voices`
 * ({ engine: { language: voice } }), one voice per language. */
function LanguageVoices({
  engines,
  defaultEngineId,
  saver: { settings, save, errorFor },
}: {
  engines: Engine[];
  defaultEngineId: string | null;
  saver: SettingsSaver;
}) {
  const models = useModelsStore((s) => s.models);
  const [query, setQuery] = useState("");
  const menu = useDropdown({ onOpenChange: () => setQuery("") });
  const [editing, setEditing] = useState<string | null>(null);
  const preferred = settings.preferred_voices ?? {};
  // What the downloaded models speak, plus what the others that this
  // computer can run would (choosing one of their voices downloads it).
  const spoken = spokenLanguages(engines);
  const known = new Set(spoken.map((l) => l.language));
  const extra = [...new Set(models.filter(isAvailable).flatMap((m) => m.languages.map((t) => primaryLanguage(t) ?? "")))]
    .filter((code) => code && !known.has(code))
    .map((code) => ({ language: code, label: languageName(code), engines: [] }));
  const languages = [...spoken, ...extra].sort((x, y) => x.label.localeCompare(y.label));
  const chosen = chosenVoices(preferred, defaultEngineId);
  if (languages.length === 0 && chosen.size === 0) return null;

  const rows = languages.filter((l) => chosen.has(l.language));
  const addable = languages.filter((l) => !chosen.has(l.language));
  const q = query.trim().toLowerCase();
  const matching = q ? addable.filter((l) => l.label.toLowerCase().includes(q) || l.language === q) : addable;
  const editingLanguage = languages.find((l) => l.language === editing);

  function voiceText(language: string): string {
    const c = chosen.get(language);
    if (!c) return "Automatic";
    const model = models.find((m) => m.id === c.engineId)?.display_name ?? c.engineId;
    const voice = engines.find((e) => e.id === c.engineId)?.voices.find((v) => v.id === c.voiceId)?.name ?? c.voiceId;
    return `${model} · ${voice}`;
  }

  return (
    <SettingsGroup title="Languages" id="settings-language-voices">
      <SettingItem
        label="Voice per language"
        description="A new book gets a voice that speaks its language by itself. Add a language to always use a voice you choose for it."
        error={errorFor("preferred_voices")}
      >
        <span className="settings-language-add" ref={menu.wrapRef}>
          <Button
            ref={menu.triggerRef}
            id="settings-language-voice-add"
            className="settings-voice-button"
            disabled={addable.length === 0}
            {...menu.triggerProps}
          >
            Add language
          </Button>
          {menu.open && (
            <Menu
              className="settings-language-add-menu"
              label="Add language"
              onClose={menu.close}
              anchor={menu.triggerRef}
              align="end"
              search={{ value: query, onChange: setQuery, placeholder: "Search languages" }}
            >
              {matching.length === 0 && <EmptyState className="settings-language-none">No language matches</EmptyState>}
              {matching.map((l) => (
                <MenuItem
                  key={l.language}
                  data-language={l.language}
                  onSelect={() => {
                    menu.close(false);
                    setEditing(l.language);
                  }}
                >
                  {l.label}
                </MenuItem>
              ))}
            </Menu>
          )}
        </span>
      </SettingItem>
      {rows.map((l) => (
        <SettingItem key={l.language} label={l.label}>
          <Button
            id={`settings-language-voice-${l.language}`}
            className="settings-voice-button"
            aria-label={`Voice for ${l.label}: ${voiceText(l.language)}`}
            onClick={() => setEditing(l.language)}
          >
            {voiceText(l.language)}
          </Button>
        </SettingItem>
      ))}
      {editing && (
        <LanguageVoiceDialog
          language={editing}
          label={editingLanguage?.label ?? languageName(editing)}
          current={chosen.get(editing) ?? null}
          firstModel={
            editingLanguage?.engines.find((e) => e.engine.id === defaultEngineId)?.engine.id ??
            editingLanguage?.engines[0]?.engine.id ??
            models.find((m) => isAvailable(m) && m.languages.some((t) => primaryLanguage(t) === editing))?.id ??
            defaultEngineId ??
            "kokoro"
          }
          onSave={(choice) => save({ preferred_voices: withChosenVoice(preferred, editing, choice) })}
          onClose={() => setEditing(null)}
        />
      )}
    </SettingsGroup>
  );
}

/** The voice menu for one language: the Prepare dialog's model and voice
 * list. Choosing a voice on a model that isn't downloaded downloads it,
 * since a book can only move to a downloaded model. */
function LanguageVoiceDialog({
  language,
  label,
  current,
  firstModel,
  onSave,
  onClose,
}: {
  language: string;
  label: string;
  current: { engineId: string; voiceId: string } | null;
  firstModel: string;
  onSave: (choice: { engineId: string; voiceId: string } | null) => Promise<unknown> | void;
  onClose: () => void;
}) {
  const models = useModelsStore((s) => s.models);
  const downloadModel = useModelsStore((s) => s.download);
  const [modelId, setModelId] = useState(current?.engineId ?? firstModel);
  const [voiceId, setVoiceId] = useState<string | null>(current?.voiceId ?? null);
  const [error, setError] = useState<string | null>(null);
  const own = useMemo(() => ({ engine_id: current?.engineId, voice_id: current?.voiceId }), [current?.engineId, current?.voiceId]);
  const choose = useCallback((m: string, v: string | null) => {
    setModelId(m);
    setVoiceId(v);
  }, []);
  const model = models.find((m) => m.id === modelId);

  async function use() {
    if (!voiceId) return;
    setError(null);
    try {
      // One that isn't downloaded yet downloads first.
      if (model && model.optional && !model.enabled) await downloadModel(model.id);
      await onSave({ engineId: modelId, voiceId });
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <Modal title={`Voice for ${label}`} className="prepare-dialog language-voice-dialog" onClose={onClose}>
      <div className="prepare-body">
        <p className="prepare-summary">New books in {label} get this voice.</p>
        <VoiceChooser language={language} modelId={modelId} voiceId={voiceId} onChoose={choose} own={own} onError={setError} />
        {error && <ErrorText>{error}</ErrorText>}
        <div className="modal-actions">
          {current && (
            <Button
              className="language-voice-automatic"
              onClick={() => {
                void onSave(null);
                onClose();
              }}
            >
              Use automatic
            </Button>
          )}
          <Button className="settings-voice-button" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="primary" className="settings-save" disabled={!voiceId} onClick={() => void use()}>
            Use this voice
          </Button>
        </div>
      </div>
    </Modal>
  );
}
