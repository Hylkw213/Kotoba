import { act, useRef, useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MenuItem } from "../atoms/MenuItem";
import { useDropdown } from "../hooks/useDropdown";
import { Menu, MenuLabel, MenuSeparator, Popover } from "./Menu";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

const key = (k: string, target: Element = document.activeElement ?? document.body) =>
  act(() => void target.dispatchEvent(new KeyboardEvent("keydown", { key: k, bubbles: true })));
const items = () => [...container.querySelectorAll<HTMLElement>('[role^="menuitem"]')];

function Example({ onPick = () => {} }: { onPick?: (v: string) => void }) {
  const menu = useDropdown();
  return (
    <span ref={menu.wrapRef}>
      <button ref={menu.triggerRef} className="trigger" {...menu.triggerProps}>
        Open
      </button>
      {menu.open && (
        <Menu label="Example" onClose={menu.close}>
          <MenuLabel>Pick one</MenuLabel>
          <MenuItem onSelect={() => onPick("a")}>A</MenuItem>
          <MenuItem disabled>B</MenuItem>
          <MenuSeparator />
          <MenuItem danger onSelect={() => onPick("c")}>
            C
          </MenuItem>
        </Menu>
      )}
    </span>
  );
}

describe("Menu", () => {
  it("opens from its trigger, focuses the first item, and walks the enabled items with the arrows", () => {
    act(() => root.render(<Example />));
    const trigger = container.querySelector<HTMLButtonElement>(".trigger")!;
    expect(trigger.getAttribute("aria-haspopup")).toBe("menu");
    act(() => trigger.click());
    expect(trigger.getAttribute("aria-expanded")).toBe("true");
    expect(container.querySelector('[role="menu"]')!.getAttribute("aria-label")).toBe("Example");
    expect(document.activeElement?.textContent).toBe("A");
    key("ArrowDown");
    expect(document.activeElement?.textContent).toBe("C"); // B is disabled
    key("ArrowDown");
    expect(document.activeElement?.textContent).toBe("A");
    key("End");
    expect(document.activeElement?.textContent).toBe("C");
    key("Home");
    expect(document.activeElement?.textContent).toBe("A");
    expect(items()[2].className).toContain("ui-menu-item--danger");
  });

  it("Escape closes and hands focus back; a press outside closes; Tab closes", () => {
    act(() => root.render(<Example />));
    const trigger = container.querySelector<HTMLButtonElement>(".trigger")!;
    act(() => trigger.click());
    key("Escape");
    expect(container.querySelector('[role="menu"]')).toBeNull();
    expect(document.activeElement).toBe(trigger);

    act(() => trigger.click());
    act(() => void document.body.dispatchEvent(new MouseEvent("mousedown", { bubbles: true })));
    expect(container.querySelector('[role="menu"]')).toBeNull();

    act(() => trigger.click());
    key("Tab");
    expect(container.querySelector('[role="menu"]')).toBeNull();
  });

  it("runs an item's onSelect", () => {
    const onPick = vi.fn();
    act(() => root.render(<Example onPick={onPick} />));
    act(() => container.querySelector<HTMLButtonElement>(".trigger")!.click());
    act(() => items()[0].click());
    expect(onPick).toHaveBeenCalledWith("a");
  });

  it("focuses the checked item, and marks checked items as radio choices", () => {
    act(() =>
      root.render(
        <Menu label="Mode" onClose={() => {}}>
          <MenuItem checked={false}>One</MenuItem>
          <MenuItem checked description="The second">
            Two
          </MenuItem>
        </Menu>,
      ),
    );
    expect(items().map((i) => i.getAttribute("role"))).toEqual(["menuitemradio", "menuitemradio"]);
    expect(document.activeElement?.textContent).toContain("Two");
    expect(container.querySelector(".ui-menu-item-desc")!.textContent).toBe("The second");
  });
});

describe("Menu with search", () => {
  function Searchable({ onPick }: { onPick: (v: string) => void }) {
    const [q, setQ] = useState("");
    const all = ["Danish", "Dutch", "English"].filter((n) => n.toLowerCase().includes(q.toLowerCase()));
    return (
      <Menu label="Add language" onClose={() => {}} search={{ value: q, onChange: setQ, placeholder: "Search languages" }}>
        {all.map((n) => (
          <MenuItem key={n} onSelect={() => onPick(n)}>
            {n}
          </MenuItem>
        ))}
      </Menu>
    );
  }

  it("focuses the field on opening, filters as you type, Enter picks the first match, arrows go into the list and back", () => {
    const onPick = vi.fn();
    act(() => root.render(<Searchable onPick={onPick} />));
    const field = container.querySelector<HTMLInputElement>(".ui-menu-search")!;
    expect(document.activeElement).toBe(field);
    expect(container.querySelector('[role="menu"]')!.getAttribute("aria-label")).toBe("Add language");
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    act(() => {
      setter.call(field, "d");
      field.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(items().map((i) => i.textContent)).toEqual(["Danish", "Dutch"]);
    key("ArrowDown", field);
    expect(document.activeElement?.textContent).toBe("Danish");
    key("ArrowUp");
    expect(document.activeElement).toBe(field);
    act(() => {
      setter.call(field, "dut");
      field.dispatchEvent(new Event("input", { bubbles: true }));
    });
    key("Enter", field);
    expect(onPick).toHaveBeenCalledWith("Dutch");
  });

  it("with an anchor, sits fixed below it", () => {
    function Anchored() {
      const ref = useRef<HTMLButtonElement>(null);
      return (
        <>
          <button ref={ref}>Add</button>
          <Popover label="P" anchor={ref} align="end">
            body
          </Popover>
        </>
      );
    }
    act(() => root.render(<Anchored />));
    const panel = container.querySelector<HTMLElement>('[role="dialog"]')!;
    expect(panel.className).toContain("ui-popover--anchored");
    expect(panel.style.position).toBe("fixed");
    expect(panel.style.top).not.toBe("");
  });
});

describe("Popover", () => {
  it("is a dialog that Escape closes, wherever the focus is", () => {
    const onClose = vi.fn();
    act(() =>
      root.render(
        <Popover label="Speed" onClose={onClose}>
          body
        </Popover>,
      ),
    );
    expect(container.querySelector('[role="dialog"]')!.getAttribute("aria-label")).toBe("Speed");
    key("Escape", document.body);
    expect(onClose).toHaveBeenCalledWith(true);
  });
});
