import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NumberField } from "../molecules/NumberField";
import { SearchField } from "../molecules/SearchField";
import { Select, TextArea, TextInput } from "./Field";
import { Switch } from "./Switch";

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

describe("fields", () => {
  it("give the text box, dropdown and text area one look with a small size", () => {
    act(() =>
      root.render(
        <>
          <TextInput aria-label="Name" />
          <Select size="sm" aria-label="Speed">
            <option>1</option>
          </Select>
          <TextArea aria-label="Note" />
        </>,
      ),
    );
    const [input, select, area] = [...container.querySelectorAll<HTMLElement>(".ui-field")];
    expect(input.getAttribute("type")).toBe("text");
    expect(select.className).toBe("ui-field ui-field--sm ui-select");
    expect(area.className).toBe("ui-field ui-textarea");
  });

  it("Switch is a checkbox with role switch", () => {
    const onChange = vi.fn();
    act(() => root.render(<Switch label="Highlight word" checked={false} onChange={onChange} />));
    const box = container.querySelector<HTMLInputElement>('input[role="switch"]')!;
    expect(box.getAttribute("aria-label")).toBe("Highlight word");
    act(() => box.click());
    expect(onChange).toHaveBeenCalledWith(true);
  });

  it("NumberField saves on Enter, clamped, not per keystroke", () => {
    const onCommit = vi.fn();
    act(() => root.render(<NumberField id="n" value={2} unit="engines" min={1} max={4} onCommit={onCommit} />));
    const input = container.querySelector<HTMLInputElement>("#n")!;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    act(() => {
      setter.call(input, "9");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(onCommit).not.toHaveBeenCalled();
    act(() => input.dispatchEvent(new FocusEvent("focusout", { bubbles: true })));
    expect(onCommit).toHaveBeenCalledWith(4);
    expect(container.querySelector(".ui-number-field-unit")!.textContent).toBe("engines");
  });

  it("SearchField reports what is typed", () => {
    const onChange = vi.fn();
    act(() => root.render(<SearchField label="Search library" value="" onChange={onChange} />));
    const input = container.querySelector<HTMLInputElement>('input[type="search"]')!;
    expect(input.getAttribute("aria-label")).toBe("Search library");
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!;
    act(() => {
      setter.call(input, "hyde");
      input.dispatchEvent(new Event("input", { bubbles: true }));
    });
    expect(onChange).toHaveBeenCalledWith("hyde");
  });
});
