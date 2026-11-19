import { useCallback, useEffect, useRef, useState } from "react";

/** Same extraction SettingsDialog's live-save blocks use (`String(err)`). */
export function errorMessage(err: unknown): string {
  return String(err);
}

/** Wraps a fire-and-forget async handler: never rejects, tracks `pending`
 * and the last failure's message, and ignores results after unmount.
 * `run` resolves true on success, false on failure. */
export function useAsyncAction(): {
  run: (fn: () => Promise<void>) => Promise<boolean>;
  pending: boolean;
  error: string | null;
} {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const aliveRef = useRef(true);
  useEffect(() => {
    aliveRef.current = true; // StrictMode remount
    return () => {
      aliveRef.current = false;
    };
  }, []);

  const run = useCallback(async (fn: () => Promise<void>): Promise<boolean> => {
    setPending(true);
    setError(null);
    try {
      await fn();
      return true;
    } catch (err) {
      if (aliveRef.current) setError(errorMessage(err));
      return false;
    } finally {
      if (aliveRef.current) setPending(false);
    }
  }, []);

  return { run, pending, error };
}
