import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Card, EmptyState, Notice, PageHeader, ProgressBar, SectionHeader, SectionTitle, StatusDot } from "./index";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;
const show = (node: ReactNode) => act(() => root.render(node));
const find = (sel: string) => container.querySelector<HTMLElement>(sel);

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("ProgressBar", () => {
  it("fills to its value, kept between 0 and 100, and says it", () => {
    show(<ProgressBar value={140} label="Preparing" valueText="nearly there" />);
    const bar = find('[role="progressbar"]')!;
    expect(bar.getAttribute("aria-valuenow")).toBe("100");
    expect(bar.getAttribute("aria-valuetext")).toBe("nearly there");
    expect(find(".ui-progress-bar-fill")!.style.width).toBe("100%");
  });
  it("has no fill or number while the amount is unknown", () => {
    show(<ProgressBar value={null} label="Starting" />);
    expect(find('[role="progressbar"]')!.hasAttribute("aria-valuenow")).toBe(false);
    expect(find(".ui-progress-bar-fill")).toBeNull();
  });
  it("is hidden from screen readers without a label", () => {
    show(<ProgressBar value={10} />);
    expect(find('[role="progressbar"]')).toBeNull();
    expect(find(".ui-progress-bar")!.getAttribute("aria-hidden")).toBe("true");
  });
});

describe("titles and headers", () => {
  it("SectionTitle takes its outline level and count", () => {
    show(<SectionTitle as="h2" size="md" count={0}>Up next</SectionTitle>);
    expect(find("h2")!.textContent).toBe("Up next 0");
  });
  it("SectionTitle folds what is under it", () => {
    const onToggle = vi.fn();
    show(<SectionTitle folded onToggle={onToggle}>Sci-fi</SectionTitle>);
    const button = find("h3 button") as HTMLButtonElement;
    expect(button.getAttribute("aria-expanded")).toBe("false");
    act(() => button.click());
    expect(onToggle).toHaveBeenCalledOnce();
  });
  it("PageHeader and SectionHeader hold a title and tools", () => {
    show(<><PageHeader title="Library"><button>Sort</button></PageHeader><SectionHeader title="Done" count={2} action={<button>Clear</button>} /></>);
    expect(find("h1")!.textContent).toBe("Library");
    expect(find("h2")!.textContent).toBe("Done 2");
    expect(container.querySelectorAll("button")).toHaveLength(2);
  });
});

describe("EmptyState, Notice, Card", () => {
  it("EmptyState is one line, or a title with a way out", () => {
    show(<EmptyState>None yet.</EmptyState>);
    expect(find("h2")).toBeNull();
    show(<EmptyState role="alert" title="Failed" action={<button>Again</button>}>Why</EmptyState>);
    expect(find('[role="alert"]')!.textContent).toBe("FailedWhyAgain");
  });
  it("Notice is dismissed by its named ✕, and has none without onDismiss", () => {
    const onDismiss = vi.fn();
    show(<Notice status="error" onDismiss={onDismiss} dismissLabel="Dismiss it">Down</Notice>);
    act(() => find('[aria-label="Dismiss it"]')!.click());
    expect(onDismiss).toHaveBeenCalledOnce();
    show(<Notice>Down</Notice>);
    expect(find("button")).toBeNull();
  });
  it("Card renders the element asked for; StatusDot is decoration", () => {
    show(<Card as="ul" rows><li>One</li><li><StatusDot tone="ok" /></li></Card>);
    expect(find("ul.ui-card--rows")).not.toBeNull();
    expect(find(".ui-status-dot")!.getAttribute("aria-hidden")).toBe("true");
  });
});
