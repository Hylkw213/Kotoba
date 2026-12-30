import { useEffect, useState, type ComponentType } from "react";

/** Parts of the app the window doesn't show when it opens: their code isn't
 * in the first script, which has to be read before anything can be seen (ADR
 * 0057). `loadLaterParts` brings all of them in moments later, so that they
 * open like the rest; one that is wanted sooner loads by itself. */
const parts: (() => Promise<void>)[] = [];

/** A component whose code comes later: `later(() => import("./Foo").then((m) => m.Foo))`.
 * Shows nothing until it is there. At the top of a module, not in a component. */
export function later<P extends object>(load: () => Promise<ComponentType<P>>): ComponentType<P> {
  let Part: ComponentType<P> | null = null;
  let loading: Promise<void> | null = null;
  const ready = () =>
    (loading ??= load().then(
      (component) => {
        Part = component;
      },
      (err: unknown) => {
        loading = null; // the next time it is opened tries again
        console.error("[later] a part of the app didn't load:", err);
      },
    ));
  parts.push(ready);

  return function Later(props: P) {
    const [, setLoaded] = useState(Part !== null);
    useEffect(() => {
      if (Part) return;
      let live = true;
      void ready().then(() => live && setLoaded(true));
      return () => {
        live = false;
      };
    }, []);
    return Part ? <Part {...props} /> : null;
  };
}

export async function loadLaterParts(): Promise<void> {
  await Promise.all(parts.map((ready) => ready()));
}
