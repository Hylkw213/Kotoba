/** Keys that belong to an input method. While Japanese, Chinese or Korean is
 * being typed, Enter takes the word, the arrows choose one and Escape gives it
 * up: they aren't the app's yet, or Enter in a search would already go to a
 * result. Stopped here, before every other handler; the input method itself
 * doesn't notice. Returns a cleanup function. */
export function keepComposingKeysFromApp(target: Window = window): () => void {
  const listener = (e: KeyboardEvent) => {
    // 229: "the input method has it", for the browsers where the key that ends
    // the composing comes just after it.
    if (e.isComposing || e.keyCode === 229) e.stopImmediatePropagation();
  };
  target.addEventListener("keydown", listener, true);
  return () => target.removeEventListener("keydown", listener, true);
}
