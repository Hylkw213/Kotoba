import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { attachKeyboardShortcuts, attachLibrarySpace, type KeyboardShortcutActions } from "./keyboardShortcuts";
import { SPEED_MAX, SPEED_MIN } from "./constants";
import { closeModal, openModal } from "../ui/hooks/modalState";

function makeActions(overrides: Partial<KeyboardShortcutActions> = {}): KeyboardShortcutActions {
  return {
    toggle: vi.fn(),
    seekRelativeSentence: vi.fn(),
    skip: vi.fn(),
    bookmark: vi.fn(),
    saySlowly: vi.fn(),
    prevChapter: vi.fn(),
    nextChapter: vi.fn(),
    getSpeed: vi.fn(() => 1.0),
    setSpeed: vi.fn(),
    toggleHelp: vi.fn(),
    isHelpOpen: vi.fn(() => false),
    closeHelp: vi.fn(),
    toggleFocus: vi.fn(),
    isFocusMode: vi.fn(() => false),
    exitFocus: vi.fn(),
    toggleSidebar: vi.fn(),
    ...overrides,
  };
}

function dispatch(key: string, init: KeyboardEventInit = {}, target: EventTarget = document): boolean {
  const evt = new KeyboardEvent("keydown", { key, bubbles: true, cancelable: true, ...init });
  return target.dispatchEvent(evt);
}

describe("keyboardShortcuts", () => {
  let detach: () => void;
  let actions: KeyboardShortcutActions;
  let input: HTMLInputElement;

  beforeEach(() => {
    actions = makeActions();
    detach = attachKeyboardShortcuts(document, actions);
    input = document.createElement("input");
    document.body.appendChild(input);
  });

  afterEach(() => {
    detach();
    input.remove();
  });

  it("Space toggles play/pause and prevents the default scroll", () => {
    const prevented = !dispatch(" ");
    expect(actions.toggle).toHaveBeenCalledTimes(1);
    expect(prevented).toBe(true);
  });

  it("ArrowRight/ArrowLeft seek to the next/previous sentence", () => {
    dispatch("ArrowRight");
    dispatch("ArrowLeft");
    expect(actions.seekRelativeSentence).toHaveBeenNthCalledWith(1, 1);
    expect(actions.seekRelativeSentence).toHaveBeenNthCalledWith(2, -1);
  });

  it("J / L skip back / forward (either case), but not with Shift, modifiers or in a text field", () => {
    dispatch("j");
    dispatch("L");
    expect(actions.skip).toHaveBeenNthCalledWith(1, -1);
    expect(actions.skip).toHaveBeenNthCalledWith(2, 1);
    dispatch("J", { shiftKey: true });
    dispatch("l", { ctrlKey: true });
    dispatch("j", {}, input);
    expect(actions.skip).toHaveBeenCalledTimes(2);
    expect(actions.seekRelativeSentence).not.toHaveBeenCalled();
  });

  it("Shift+ArrowRight/Left navigates chapters instead of sentences", () => {
    dispatch("ArrowRight", { shiftKey: true });
    dispatch("ArrowLeft", { shiftKey: true });
    expect(actions.nextChapter).toHaveBeenCalledTimes(1);
    expect(actions.prevChapter).toHaveBeenCalledTimes(1);
    expect(actions.seekRelativeSentence).not.toHaveBeenCalled();
  });

  it("Shift+ArrowUp/ArrowDown adjust speed by 0.05", () => {
    actions = makeActions({ getSpeed: () => 1.0 });
    detach();
    detach = attachKeyboardShortcuts(document, actions);
    dispatch("ArrowUp", { shiftKey: true });
    expect(actions.setSpeed).toHaveBeenCalledWith(1.05);
    dispatch("ArrowDown", { shiftKey: true });
    expect(actions.setSpeed).toHaveBeenLastCalledWith(0.95);
  });

  it("ArrowUp/ArrowDown adjust speed by 0.1, clamped to SPEED_MIN/MAX", () => {
    actions = makeActions({ getSpeed: () => 1.0 });
    detach();
    detach = attachKeyboardShortcuts(document, actions);
    dispatch("ArrowUp");
    expect(actions.setSpeed).toHaveBeenCalledWith(1.1);

    actions = makeActions({ getSpeed: () => SPEED_MAX });
    detach();
    detach = attachKeyboardShortcuts(document, actions);
    dispatch("ArrowUp");
    expect(actions.setSpeed).toHaveBeenCalledWith(SPEED_MAX);

    actions = makeActions({ getSpeed: () => SPEED_MIN });
    detach();
    detach = attachKeyboardShortcuts(document, actions);
    dispatch("ArrowDown");
    expect(actions.setSpeed).toHaveBeenCalledWith(SPEED_MIN);
  });

  it("? toggles the help overlay", () => {
    dispatch("?");
    expect(actions.toggleHelp).toHaveBeenCalledTimes(1);
  });

  it("Escape closes the help overlay only when it's open", () => {
    dispatch("Escape");
    expect(actions.closeHelp).not.toHaveBeenCalled();

    actions = makeActions({ isHelpOpen: () => true });
    detach();
    detach = attachKeyboardShortcuts(document, actions);
    dispatch("Escape");
    expect(actions.closeHelp).toHaveBeenCalledTimes(1);
  });

  it("f toggles focus mode; Shift+F is left alone", () => {
    const prevented = !dispatch("f");
    expect(actions.toggleFocus).toHaveBeenCalledTimes(1);
    expect(prevented).toBe(true);
    dispatch("F", { shiftKey: true });
    expect(actions.toggleFocus).toHaveBeenCalledTimes(1);
  });

  it("with Caps Lock on, the letters do the same", () => {
    dispatch("B");
    dispatch("S");
    expect(actions.bookmark).toHaveBeenCalledTimes(1);
    expect(actions.saySlowly).toHaveBeenCalledTimes(1);
    expect(actions.toggleSidebar).not.toHaveBeenCalled();
    dispatch("b", { shiftKey: true });
    expect(actions.toggleSidebar).toHaveBeenCalledTimes(1);
    expect(actions.bookmark).toHaveBeenCalledTimes(1);
  });

  it("a key that is held down switches something once, and steps on", () => {
    for (const key of [" ", "b", "f", "s", "?"]) expect(dispatch(key, { repeat: true })).toBe(false);
    dispatch("B", { shiftKey: true, repeat: true });
    for (const name of ["toggle", "bookmark", "toggleFocus", "saySlowly", "toggleHelp", "toggleSidebar"] as const)
      expect(actions[name]).not.toHaveBeenCalled();
    dispatch("ArrowRight", { repeat: true });
    dispatch("l", { repeat: true });
    expect(actions.seekRelativeSentence).toHaveBeenCalledTimes(1);
    expect(actions.skip).toHaveBeenCalledTimes(1);
  });

  it("b bookmarks and Shift+B toggles the sidebar; typing in an input is ignored", () => {
    const prevented = !dispatch("b");
    expect(actions.bookmark).toHaveBeenCalledTimes(1);
    expect(actions.toggleSidebar).not.toHaveBeenCalled();
    expect(prevented).toBe(true);
    dispatch("B", { shiftKey: true });
    expect(actions.toggleSidebar).toHaveBeenCalledTimes(1);
    expect(actions.bookmark).toHaveBeenCalledTimes(1);
    dispatch("b", {}, input);
    dispatch("B", { shiftKey: true }, input);
    expect(actions.bookmark).toHaveBeenCalledTimes(1);
    expect(actions.toggleSidebar).toHaveBeenCalledTimes(1);
  });

  it("Escape leaves focus mode when the help overlay isn't open, and prefers closing help when it is", () => {
    actions = makeActions({ isFocusMode: () => true });
    detach();
    detach = attachKeyboardShortcuts(document, actions);
    dispatch("Escape");
    expect(actions.exitFocus).toHaveBeenCalledTimes(1);

    actions = makeActions({ isFocusMode: () => true, isHelpOpen: () => true });
    detach();
    detach = attachKeyboardShortcuts(document, actions);
    dispatch("Escape");
    expect(actions.closeHelp).toHaveBeenCalledTimes(1);
    expect(actions.exitFocus).not.toHaveBeenCalled();
  });

  it("ignores events with ctrl, meta, or alt held", () => {
    dispatch(" ", { ctrlKey: true });
    dispatch(" ", { metaKey: true });
    dispatch(" ", { altKey: true });
    expect(actions.toggle).not.toHaveBeenCalled();
  });

  it("ignores events targeting an input, textarea, select, or contenteditable element", () => {
    dispatch(" ", {}, input);
    expect(actions.toggle).not.toHaveBeenCalled();

    const textarea = document.createElement("textarea");
    document.body.appendChild(textarea);
    dispatch(" ", {}, textarea);
    expect(actions.toggle).not.toHaveBeenCalled();
    textarea.remove();

    const select = document.createElement("select");
    document.body.appendChild(select);
    dispatch(" ", {}, select);
    expect(actions.toggle).not.toHaveBeenCalled();
    select.remove();

    const editable = document.createElement("div");
    // jsdom doesn't implement the `contentEditable` IDL property (setting it
    // is a silent no-op there), so set the attribute directly — this is
    // also exactly what `isEditableTarget`'s attribute fallback checks.
    editable.setAttribute("contenteditable", "true");
    document.body.appendChild(editable);
    dispatch(" ", {}, editable);
    expect(actions.toggle).not.toHaveBeenCalled();
    editable.remove();
  });

  it("detaching the listener stops handling further events", () => {
    detach();
    dispatch(" ");
    expect(actions.toggle).not.toHaveBeenCalled();
  });

  describe("while a modal is open (data-modal-open on document.body)", () => {
    afterEach(() => {
      // Belt-and-braces cleanup in case a test fails before its own
      // closeModal() runs, so the attribute never leaks into later tests.
      document.body.removeAttribute("data-modal-open");
    });

    it("suppresses Space, arrows, and ?", () => {
      openModal();
      dispatch(" ");
      dispatch("ArrowLeft");
      dispatch("ArrowRight");
      dispatch("ArrowUp");
      dispatch("ArrowDown");
      dispatch("?");
      closeModal();

      expect(actions.toggle).not.toHaveBeenCalled();
      expect(actions.seekRelativeSentence).not.toHaveBeenCalled();
      expect(actions.setSpeed).not.toHaveBeenCalled();
      expect(actions.toggleHelp).not.toHaveBeenCalled();
    });

    it("also suppresses this module's own Escape-closes-help handling", () => {
      actions = makeActions({ isHelpOpen: () => true });
      detach();
      detach = attachKeyboardShortcuts(document, actions);

      openModal();
      dispatch("Escape");
      closeModal();

      expect(actions.closeHelp).not.toHaveBeenCalled();
    });

    it("stops suppressing once every modal has closed (counter, not a flag)", () => {
      openModal();
      openModal(); // two "modals" open at once
      closeModal(); // only one closes
      dispatch(" ");
      expect(actions.toggle).not.toHaveBeenCalled();

      closeModal(); // the last one closes
      dispatch(" ");
      expect(actions.toggle).toHaveBeenCalledTimes(1);
    });

    it("resumes handling shortcuts once the modal closes", () => {
      openModal();
      closeModal();
      dispatch(" ");
      expect(actions.toggle).toHaveBeenCalledTimes(1);
    });
  });
});

describe("library Space", () => {
  let detach: () => void;
  let toggle: ReturnType<typeof vi.fn<() => void>>;
  beforeEach(() => {
    toggle = vi.fn<() => void>();
    detach = attachLibrarySpace(document, toggle);
  });
  afterEach(() => {
    detach();
    document.body.innerHTML = "";
  });

  it("plays/pauses on Space and stops the page from scrolling", () => {
    expect(dispatch(" ")).toBe(false);
    expect(toggle).toHaveBeenCalledTimes(1);
  });

  it("wins over a control focused by a mouse click", () => {
    const card = document.createElement("div");
    card.tabIndex = 0;
    const own = vi.fn();
    card.addEventListener("keydown", own);
    document.body.appendChild(card);
    dispatch(" ", {}, card);
    expect(toggle).toHaveBeenCalledTimes(1);
    expect(own).not.toHaveBeenCalled();
  });

  it("leaves typing, modals, modifiers and other keys alone", () => {
    const input = document.createElement("input");
    document.body.appendChild(input);
    expect(dispatch(" ", {}, input)).toBe(true);
    dispatch(" ", { ctrlKey: true });
    dispatch(" ", { repeat: true });
    dispatch("ArrowDown");
    dispatch("k");
    openModal();
    dispatch(" ");
    closeModal();
    expect(toggle).not.toHaveBeenCalled();
  });
});
