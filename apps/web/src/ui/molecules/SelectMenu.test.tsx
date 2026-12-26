import { act, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { SelectMenu } from "./SelectMenu";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;
const onPick = vi.fn();

function Example() {
  const [value, setValue] = useState("new");
  return (
    <SelectMenu
      label="Order"
      options={[[["new", "Newest"]], [["title", "By title"], ["author", "By author"], ["tag", "Tag"]]]}
      value={value}
      onChange={(v) => {
        onPick(v);
        setValue(v);
      }}
    />
  );
}

beforeEach(() => {
  onPick.mockClear();
  container = document.body.appendChild(document.createElement("div"));
  root = createRoot(container);
  act(() => root.render(<Example />));
});
afterEach(() => {
  vi.useRealTimers();
  act(() => root.unmount());
  container.remove();
});

const trigger = () => container.querySelector<HTMLButtonElement>("button[aria-haspopup]")!;
const list = () => container.querySelector('[role="menu"]');
const items = () => [...container.querySelectorAll<HTMLButtonElement>('[role="menuitemradio"]')];
const focused = () => document.activeElement?.textContent;
const key = (k: string, init: KeyboardEventInit = {}) => {
  const e = new KeyboardEvent("keydown", { key: k, bubbles: true, cancelable: true, ...init });
  act(() => void document.activeElement!.dispatchEvent(e));
  return e;
};

describe("SelectMenu", () => {
  it("names itself and its choice, and marks the choice in its menu", () => {
    expect(trigger().getAttribute("aria-label")).toBe("Order, Newest");
    expect(trigger().querySelector(".ui-select-menu-value")!.textContent).toBe("Newest");
    act(() => trigger().click());
    expect(trigger().getAttribute("aria-expanded")).toBe("true");
    expect(list()!.getAttribute("aria-label")).toBe("Order");
    expect(items().map((i) => [i.textContent, i.getAttribute("aria-checked")])).toEqual([
      ["Newest", "true"],
      ["By title", "false"],
      ["By author", "false"],
      ["Tag", "false"],
    ]);
    expect(items()[0].querySelector(".ui-menu-item-check svg")).not.toBeNull();
    expect(items()[1].querySelector(".ui-menu-item-check svg")).toBeNull();
    expect(container.querySelectorAll('[role="separator"]')).toHaveLength(1);
  });

  it("picking one reports it, closes and gives focus back; the chosen one again changes nothing", () => {
    act(() => trigger().click());
    act(() => items()[2].click());
    expect(onPick.mock.calls).toEqual([["author"]]);
    expect(list()).toBeNull();
    expect(document.activeElement).toBe(trigger());
    expect(trigger().getAttribute("aria-label")).toBe("Order, By author");
    act(() => trigger().click());
    expect(focused()).toBe("By author");
    act(() => items()[2].click());
    expect(onPick).toHaveBeenCalledTimes(1);
    expect(list()).toBeNull();
  });

  it("the up and down arrows open it on the choice in use; Escape and Tab close it", () => {
    for (const k of ["ArrowDown", "ArrowUp"]) {
      act(() => trigger().focus());
      key(k);
      expect(focused()).toBe("Newest");
      key("End");
      expect(focused()).toBe("Tag");
      key("Escape");
      expect(list()).toBeNull();
      expect(document.activeElement).toBe(trigger());
    }
    key("ArrowDown");
    expect(key("Tab").defaultPrevented).toBe(false);
    expect(list()).toBeNull();
    expect(onPick).not.toHaveBeenCalled();
  });

  it("typing jumps to a choice: the same letter to the next one, more letters to that word", () => {
    vi.useFakeTimers();
    act(() => trigger().focus());
    key("b"); // closed: opens on it
    expect(focused()).toBe("By title");
    key("b");
    expect(focused()).toBe("By author");
    key("b");
    expect(focused()).toBe("By title");
    vi.advanceTimersByTime(1000);
    for (const c of "by a") key(c);
    expect(focused()).toBe("By author");
    vi.advanceTimersByTime(1000);
    key("x");
    expect(focused()).toBe("By author");
    vi.advanceTimersByTime(1000);
    expect(key(" ").defaultPrevented).toBe(false); // the button's own: picks it
    expect(key("t", { ctrlKey: true }).defaultPrevented).toBe(false);
    expect(focused()).toBe("By author");
  });

  it("keeps its keys from the app's shortcuts, except Escape, Tab and combinations", () => {
    const heard: string[] = [];
    const listen = (e: KeyboardEvent) => void heard.push(e.key);
    document.addEventListener("keydown", listen);
    act(() => trigger().focus());
    for (const k of [" ", "Enter", "Escape", "Tab", "ArrowDown", "b", "End"]) key(k);
    key("k", { ctrlKey: true });
    document.removeEventListener("keydown", listen);
    expect(heard).toEqual(["Escape", "Tab", "k"]);
  });
});
