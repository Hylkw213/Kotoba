import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ErrorText, Hint } from "./Text";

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

describe("Hint and ErrorText", () => {
  it("render the element asked for; an error is an alert", () => {
    act(() =>
      root.render(
        <>
          <Hint>Help</Hint>
          <Hint as="ul" size="md" className="x" />
          <ErrorText as="div">Broken</ErrorText>
        </>,
      ),
    );
    expect(container.querySelector("p.ui-hint")!.textContent).toBe("Help");
    expect(container.querySelector("ul")!.className).toBe("ui-hint ui-hint--md x");
    const err = container.querySelector("div.ui-error-text")!;
    expect(err.getAttribute("role")).toBe("alert");
  });
});
