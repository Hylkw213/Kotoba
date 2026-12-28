/** Settings > Book languages: what the user reads, and the
 * dictionaries and models that were downloaded for it. */

import { useEffect, useState } from "react";
import * as api from "../api/learning";
import type { DictionaryState, LearningAssetsEvent, LearningModel } from "../api/learning";
import { globalEventsUrl, subscribeToEvents } from "../api/sse";
import { languagesRead, sizeText } from "../lib/learning";
import { languageChoices, languageName } from "../lib/language";
import { useAsyncAction } from "../lib/useAsyncAction";
import type { SettingsSaver } from "../lib/useSettingsSaver";
import { useReaderStore } from "../store/reader";
import { Button, Chip, EmptyState, ErrorText, Hint, Menu, MenuItem, ProgressBar, useDropdown } from "../ui";
import { IconClose } from "../ui/icons";
import { SettingItem, SettingsGroup } from "./settingsUi";

function LanguageList({ id, chosen, choices, onChange }: {
  id: string;
  chosen: string[];
  choices: { code: string; name: string }[];
  onChange: (codes: string[]) => void;
}) {
  const [query, setQuery] = useState("");
  const menu = useDropdown({ onOpenChange: () => setQuery("") });
  const q = query.trim().toLowerCase();
  const left = choices.filter((c) => !chosen.includes(c.code) && (!q || c.name.toLowerCase().includes(q) || c.code === q));
  return (
    <span className="languages-chosen" ref={menu.wrapRef}>
      {chosen.map((code) => (
        <Chip key={code} aria-label={`Remove ${languageName(code)}`} title="Remove" onClick={() => onChange(chosen.filter((c) => c !== code))}>
          {languageName(code)} <IconClose className="languages-remove" />
        </Chip>
      ))}
      <Button size="sm" id={id} ref={menu.triggerRef} {...menu.triggerProps}>
        Add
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
          {left.length === 0 && <EmptyState className="settings-language-none">No language matches</EmptyState>}
          {left.map((c) => (
            <MenuItem
              key={c.code}
              onSelect={() => {
                menu.close(true);
                onChange([...chosen, c.code]);
              }}
            >
              {c.name}
            </MenuItem>
          ))}
        </Menu>
      )}
    </span>
  );
}

export function LanguagesSetting({ saver: { settings, save, errorFor } }: { saver: SettingsSaver }) {
  const engines = useReaderStore((s) => s.engines);
  const [models, setModels] = useState<LearningModel[]>([]);
  const [dictionaries, setDictionaries] = useState<DictionaryState[]>([]);
  const action = useAsyncAction();
  const reads = settings.languages_read ?? [];

  useEffect(() => {
    api.listLearningModels().then(setModels, () => {});
    api.listDictionaries().then(setDictionaries, () => {});
    const sub = subscribeToEvents(globalEventsUrl(), {
      "learning.assets": (e: LearningAssetsEvent) => {
        if (e.models) setModels(e.models);
        if (e.dictionaries) setDictionaries(e.dictionaries);
      },
    });
    return () => sub.close();
  }, []);

  const choices = languageChoices(engines, []);

  return (
    <>
      <SettingsGroup>
        <SettingItem
          label="Languages I read"
          description={
            reads.length
              ? "Translations and word explanations come in these, the first one first."
              : `Translations and word explanations come in these. Now, from your computer: ${languagesRead([]).map(languageName).join(", ")}.`
          }
          htmlFor="settings-languages-read"
          error={errorFor("languages_read")}
        >
          <LanguageList id="settings-languages-read" chosen={reads} choices={choices} onChange={(v) => save({ languages_read: v })} />
        </SettingItem>
      </SettingsGroup>

      <SettingsGroup title="Dictionaries">
        {dictionaries.length === 0 && <Hint>None yet. Click a word in a book and Kotoba offers the one that fits.</Hint>}
        {dictionaries.map((d) => (
          <SettingItem
            key={`${d.learning}-${d.reading}`}
            label={`${languageName(d.learning)}–${languageName(d.reading)}`}
            description={`${d.name}${d.size_mb ? `, ${sizeText(d.size_mb)}` : ""} (${d.license})${d.partial ? ". A small one for now: the full one comes by itself when its site answers." : ""}`}
            error={d.error}
          >
            {d.installed ? (
              <Button size="sm" onClick={() => void action.run(async () => setDictionaries(await api.removeDictionary(d.learning, d.reading)))}>
                Remove
              </Button>
            ) : d.error ? (
              <Button size="sm" onClick={() => void action.run(async () => setDictionaries(await api.installDictionary(d.learning, d.reading)))}>
                {/* Download failed, or it is one of an older version of the app. */}
                Download again
              </Button>
            ) : (
              <>
                <ProgressBar className="languages-progress" value={d.progress || null} label="Downloading" />
                <Button size="sm" onClick={() => void action.run(async () => setDictionaries(await api.removeDictionary(d.learning, d.reading)))}>
                  Cancel
                </Button>
              </>
            )}
          </SettingItem>
        ))}
      </SettingsGroup>

      <SettingsGroup title="Models" note="Downloaded by themselves when a book first needs them.">
        {models.map((m) => (
          <SettingItem
            key={m.id}
            label={m.name}
            description={`${m.description} ${sizeText(m.size_mb)} (${m.license}).`}
            error={m.error}
          >
            {m.progress != null ? (
              <>
                <ProgressBar className="languages-progress" value={m.progress} label={`Downloading ${m.name}`} />
                <Button size="sm" onClick={() => void action.run(async () => setModels(await api.removeLearningModel(m.id)))}>
                  Cancel
                </Button>
              </>
            ) : m.downloaded ? (
              <Button size="sm" onClick={() => void action.run(async () => setModels(await api.removeLearningModel(m.id)))}>
                Remove
              </Button>
            ) : (
              <Button size="sm" onClick={() => void action.run(async () => setModels(await api.downloadLearningModel(m.id)))}>
                Download
              </Button>
            )}
          </SettingItem>
        ))}
        {action.error && <ErrorText>{action.error}</ErrorText>}
      </SettingsGroup>
    </>
  );
}
