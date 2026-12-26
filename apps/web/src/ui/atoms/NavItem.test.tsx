import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { NavItem } from "./NavItem";
import { TextButton } from "./TextButton";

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

describe("NavItem", () => {
  it("marks the current page with aria-current, or a tab with aria-selected", () => {
    act(() =>
      root.render(
        <>
          <NavItem icon={<svg />} selected>
            Library
          </NavItem>
          <NavItem role="tab" selected={false}>
            Voices
          </NavItem>
        </>,
      ),
    );
    const [page, tab] = [...container.querySelectorAll("button")];
    expect(page.getAttribute("aria-current")).toBe("page");
    expect(page.className).toContain("ui-nav-item--selected");
    expect(page.querySelector(".ui-nav-item-icon svg")).not.toBeNull();
    expect(tab.getAttribute("aria-selected")).toBe("false");
    expect(tab.hasAttribute("aria-current")).toBe(false);
  });
});

describe("NavItem badge", () => {
  it("shows a count, and nothing for 0", () => {
    act(() =>
      root.render(
        <>
          <NavItem badge={3}>Queue</NavItem>
          <NavItem badge={0}>Library</NavItem>
        </>,
      ),
    );
    const badges = container.querySelectorAll(".ui-nav-item-badge");
    expect([...badges].map((b) => b.textContent)).toEqual(["3"]);
    expect(badges[0].getAttribute("aria-hidden")).toBe("true");
  });
});

describe("TextButton", () => {
  it("is a plain button that can truncate", () => {
    act(() => root.render(<TextButton truncate>Dr. Jekyll and Mr. Hyde</TextButton>));
    const b = container.querySelector("button")!;
    expect(b.type).toBe("button");
    expect(b.className).toBe("ui-text-button ui-text-button--truncate");
  });
});
