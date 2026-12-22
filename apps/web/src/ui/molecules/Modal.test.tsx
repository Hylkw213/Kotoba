import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { isModalOpen } from "../../lib/modalState";
import { Modal } from "./Modal";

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

const escape = () => act(() => void document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true })));
const dialog = () => container.querySelector<HTMLElement>('[role="dialog"]')!;

describe("Modal", () => {
  it("names itself from the title and closes on Escape, the ✕ and a click beside it", () => {
    const onClose = vi.fn();
    act(() => root.render(<Modal title="Collections" className="collections-dialog" onClose={onClose}>body</Modal>));
    expect(dialog().getAttribute("aria-label")).toBe("Collections");
    expect(dialog().className).toBe("modal collections-dialog");
    expect(isModalOpen()).toBe(true);

    escape();
    act(() => container.querySelector<HTMLButtonElement>(".modal-close")!.click());
    act(() => container.querySelector<HTMLElement>(".modal-overlay")!.click());
    act(() => dialog().click());
    expect(onClose).toHaveBeenCalledTimes(3);
  });

  it("without onClose has no ✕ and stays up, but still counts as a modal", () => {
    act(() => root.render(<Modal title="Where are your books?" titleId="t">body</Modal>));
    expect(container.querySelector(".modal-close")).toBeNull();
    expect(dialog().getAttribute("aria-labelledby")).toBe("t");
    escape();
    expect(dialog()).not.toBeNull();
    expect(isModalOpen()).toBe(true);
  });

  it("Escape runs onEscape when given, instead of closing", () => {
    const onClose = vi.fn();
    const onEscape = vi.fn();
    act(() => root.render(<Modal title="Voice" onClose={onClose} onEscape={onEscape}>body</Modal>));
    escape();
    expect(onEscape).toHaveBeenCalledOnce();
    expect(onClose).not.toHaveBeenCalled();
  });

  it("moves focus in, leaves an autoFocus field alone, and gives focus back on close", () => {
    const opener = document.createElement("button");
    document.body.appendChild(opener);
    opener.focus();

    act(() => root.render(<Modal title="Plain" onClose={() => {}}>body</Modal>));
    expect(document.activeElement).toBe(dialog());
    act(() => root.render(<></>));
    expect(document.activeElement).toBe(opener);

    act(() =>
      root.render(
        <Modal title="Edit" onClose={() => {}}>
          <input className="first" />
          <input className="title" autoFocus />
        </Modal>,
      ),
    );
    expect(document.activeElement).toBe(container.querySelector(".title"));
    act(() => root.render(<></>));
    expect(document.activeElement).toBe(opener);
    opener.remove();
  });

  it("is a form with onSubmit", () => {
    const onSubmit = vi.fn();
    act(() =>
      root.render(
        <Modal title="Edit" onClose={() => {}} onSubmit={onSubmit}>
          <button type="submit">Save</button>
        </Modal>,
      ),
    );
    expect(dialog().tagName).toBe("FORM");
    act(() => container.querySelector<HTMLButtonElement>('button[type="submit"]')!.click());
    expect(onSubmit).toHaveBeenCalledOnce();
  });
});
