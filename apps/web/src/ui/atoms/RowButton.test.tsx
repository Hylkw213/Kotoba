import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { CoverCheck } from "./CoverCheck";
import { FilePicker } from "./FilePicker";
import { RowButton } from "./RowButton";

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

describe("RowButton", () => {
  it("is a plain button with the highlight and active looks as classes", () => {
    act(() =>
      root.render(
        <RowButton highlight active className="hit">
          Row
        </RowButton>,
      ),
    );
    const b = container.querySelector("button")!;
    expect(b.type).toBe("button");
    expect(b.className).toBe("ui-row-button ui-row-button--highlight ui-row-button--active hit");
  });
});

describe("CoverCheck", () => {
  it("renders a checkbox, a button or a hidden mark", () => {
    act(() =>
      root.render(
        <>
          <CoverCheck as="checkbox" checked onChange={() => {}} aria-label="Select A" />
          <CoverCheck as="button" aria-label="Select B" />
          <CoverCheck as="mark" checked />
        </>,
      ),
    );
    const box = container.querySelector<HTMLInputElement>("input.ui-cover-check")!;
    expect(box.type).toBe("checkbox");
    expect(box.checked).toBe(true);
    expect(container.querySelector("button.ui-cover-check")!.getAttribute("type")).toBe("button");
    const mark = container.querySelector("span.ui-cover-check")!;
    expect(mark.className).toContain("ui-cover-check--checked");
    expect(mark.getAttribute("aria-hidden")).toBe("true");
  });
});

describe("FilePicker", () => {
  it("wraps a hidden file input that gets the input props", () => {
    const onChange = vi.fn();
    act(() =>
      root.render(
        <FilePicker id="pick" multiple accept=".pdf" aria-label="Books" onChange={onChange}>
          Choose
        </FilePicker>,
      ),
    );
    const label = container.querySelector("label")!;
    expect(label.className).toContain("ui-button");
    const input = label.querySelector<HTMLInputElement>("input#pick")!;
    expect(input.type).toBe("file");
    expect(input.multiple).toBe(true);
    expect(input.accept).toBe(".pdf");
    expect(input.getAttribute("aria-label")).toBe("Books");
  });
});
