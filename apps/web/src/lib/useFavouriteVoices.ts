import { useCallback, useEffect } from "react";
import type { VoiceRef } from "../api/types";
import { useReaderStore } from "../store/reader";

const NONE: VoiceRef[] = [];

export interface FavouriteVoices {
  favourites: VoiceRef[];
  isFavourite: (engineId: string, voiceId: string) => boolean;
  toggleFavourite: (engineId: string, voiceId: string) => void;
}

/** The voices marked as favourites (an app setting), across voice models. */
export function useFavouriteVoices(): FavouriteVoices {
  const loaded = useReaderStore((s) => s.settings != null);
  const favourites = useReaderStore((s) => s.settings?.favourite_voices) ?? NONE;
  const loadSettings = useReaderStore((s) => s.loadSettings);
  const toggleFavourite = useReaderStore((s) => s.toggleFavouriteVoice);

  useEffect(() => {
    if (!loaded) void loadSettings();
  }, [loaded, loadSettings]);

  const isFavourite = useCallback(
    (engineId: string, voiceId: string) => favourites.some((f) => f.engine_id === engineId && f.voice_id === voiceId),
    [favourites],
  );
  return { favourites, isFavourite, toggleFavourite: (e, v) => void toggleFavourite(e, v) };
}
