import { useEffect, useRef, useState } from "react";
import { IconPlay, IconStop } from "./modalIcons";
import { Button } from "../ui";

/** What a form that makes a voice needs to play it before it is saved. */
export interface Listen {
  /** The preview key being played. */
  playing: string | null;
  toggle: (key: string, url: string) => void;
  /** Runs an action, showing in the panel what went wrong. */
  run: (fn: () => Promise<void>) => Promise<boolean>;
}

/** "Listen": makes a sample of the voice as the form has it now and plays it.
 * `recipe` says what that is: the sample is made again only once it differs. */
export function ListenButton({
  listen,
  recipe,
  make,
  disabled,
}: {
  listen: Listen;
  recipe: string;
  /** The sample, as base64 WAV. */
  make: () => Promise<string>;
  disabled: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const sample = useRef<{ recipe: string; url: string } | null>(null);
  const current = useRef<string | null>(recipe);
  current.current = recipe;
  useEffect(
    () => () => {
      current.current = null; // closed meanwhile: don't start talking
    },
    [],
  );
  const key = `try:${recipe}`;
  const playing = listen.playing === key;

  async function onClick(): Promise<void> {
    if (sample.current?.recipe !== recipe) {
      setBusy(true);
      const ok = await listen.run(async () => {
        sample.current = { recipe, url: `data:audio/wav;base64,${await make()}` };
      });
      if (current.current !== null) setBusy(false);
      // Changed while it was being made: that isn't what the form says now.
      if (!ok || current.current !== recipe) return;
    }
    listen.toggle(key, sample.current!.url);
  }

  return (
    <Button
      className="voice-picker-manage listen-button"
      disabled={disabled || busy}
      onClick={() => void onClick()}
    >
      {playing ? <IconStop /> : <IconPlay />}
      {busy ? "Wait\u2026" : playing ? "Stop" : "Listen"}
    </Button>
  );
}
