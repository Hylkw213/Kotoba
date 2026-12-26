/** The languages a voice model this computer can run speaks, downloaded or
 * not: the ones there is a point in learning with Kotoba. */
import { useMemo } from "react";
import { useModelsStore } from "../store/models";
import { useReaderStore } from "../store/reader";
import { primaryLanguage, spokenLanguages } from "./language";
import { isAvailable } from "./voiceModels";

export function useSpeakable(): ReadonlySet<string> {
  const engines = useReaderStore((s) => s.engines);
  const models = useModelsStore((s) => s.models);
  return useMemo(
    () =>
      new Set([
        ...spokenLanguages(engines).map((l) => l.language),
        ...models.filter(isAvailable).flatMap((m) => m.languages.map((l) => primaryLanguage(l) ?? "")),
      ]),
    [engines, models],
  );
}
