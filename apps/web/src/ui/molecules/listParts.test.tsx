import { act, type ReactNode } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ActionBar,
  Button,
  ButtonLink,
  ButtonRow,
  CloseButton,
  Cover,
  HiddenFileInput,
  IconButton,
  IconLink,
  InlineConfirm,
  ItemRow,
  ItemText,
  ModalFooter,
  ModalHeader,
  Radio,
  Surface,
  TextButton,
} from "../index";

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let container: HTMLDivElement;
let root: Root;
const show = (node: ReactNode) => act(() => root.render(node));
const find = (sel: string) => container.querySelector<HTMLElement>(sel);
const click = (sel: string) => act(() => find(sel)!.click());

beforeEach(() => {
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
});

describe("Button, ButtonLink, TextButton", () => {
  it("is type=button unless told otherwise, so it never submits by accident", () => {
    show(<Button>Go</Button>);
    expect(find("button")!.getAttribute("type")).toBe("button");
    show(<Button type="submit">Go</Button>);
    expect(find("button")!.getAttribute("type")).toBe("submit");
  });
  it("carries its variant and size, and does nothing while disabled", () => {
    const onClick = vi.fn();
    show(<Button variant="danger" size="sm" pill disabled onClick={onClick}>Delete</Button>);
    expect(find("button")!.className).toBe("ui-button ui-button--danger ui-button--sm ui-button--pill");
    click("button");
    expect(onClick).not.toHaveBeenCalled();
  });
  it("ButtonLink is a link with a button's look", () => {
    show(<ButtonLink variant="primary" href="#x">Save</ButtonLink>);
    expect(find("a.ui-button--primary")!.getAttribute("href")).toBe("#x");
  });
  it("TextButton has a size only when asked", () => {
    show(<TextButton>Title</TextButton>);
    expect(find("button")!.className).toBe("ui-text-button");
    show(<TextButton size="sm">More</TextButton>);
    expect(find(".ui-text-button--sm")).not.toBeNull();
  });
});

describe("IconButton, IconLink, CloseButton", () => {
  it("is named by its label", () => {
    const onClick = vi.fn();
    show(<IconButton label="Search" active onClick={onClick}>i</IconButton>);
    expect(find("button")!.getAttribute("aria-label")).toBe("Search");
    expect(find(".ui-icon-button--active")).not.toBeNull();
    click("button");
    expect(onClick).toHaveBeenCalledOnce();
    show(<IconLink label="Download" href="#f">i</IconLink>);
    expect(find("a")!.getAttribute("aria-label")).toBe("Download");
  });
  it("CloseButton says Close, or what it closes", () => {
    show(<CloseButton onClick={() => {}} />);
    expect(find("button")!.getAttribute("aria-label")).toBe("Close");
    show(<CloseButton label="Close the panel" onClick={() => {}} />);
    expect(find("button")!.getAttribute("aria-label")).toBe("Close the panel");
  });
});

describe("Radio, HiddenFileInput, ModalHeader", () => {
  it("Radio is a real radio in its group", () => {
    show(<><Radio name="g" aria-label="one" defaultChecked /><Radio name="g" aria-label="two" /></>);
    click('[aria-label="two"]');
    expect((find('[aria-label="one"]') as HTMLInputElement).checked).toBe(false);
  });
  it("HiddenFileInput takes files", () => {
    show(<HiddenFileInput aria-label="book" />);
    expect(find("input")!.getAttribute("type")).toBe("file");
  });
  it("ModalHeader has a heading, and a ✕ only when it can be closed", () => {
    const onClose = vi.fn();
    show(<ModalHeader title="Voices" onClose={onClose} />);
    click('[aria-label="Close"]');
    expect(onClose).toHaveBeenCalledOnce();
    show(<ModalHeader title="Voices" />);
    expect(find("h2")!.textContent).toBe("Voices");
    expect(find("button")).toBeNull();
  });
});

describe("Cover", () => {
  it("shows the picture, which says nothing to a screen reader, and reports a broken one", () => {
    const onError = vi.fn();
    show(<Cover size="md" square src="c.jpg" title="Emma" onError={onError} />);
    expect(find(".ui-cover--md.ui-cover--square img")!.getAttribute("alt")).toBe("");
    expect(container.textContent).toBe("");
    act(() => void find("img")!.dispatchEvent(new Event("error")));
    expect(onError).toHaveBeenCalledOnce();
  });
  it("is a plain tile without one, with the title or a mark on it", () => {
    show(<Cover title="Emma" />);
    expect(find("img")).toBeNull();
    expect(find(".ui-cover-blank .ui-cover-title")!.textContent).toBe("Emma");
    show(<Cover src={null} mark="PDF"><i>badge</i></Cover>);
    expect(find(".ui-cover-mark")!.textContent).toBe("PDF");
    expect(find(".ui-cover > i")).not.toBeNull();
  });
});

describe("ItemRow, ItemText", () => {
  it("opens from its title; the rest of the row stays free for its own buttons", () => {
    const onOpen = vi.fn();
    show(<ItemRow data-doc-id="a" title="Emma" tip="Emma" onOpen={onOpen} meta="Austen" trailing={<b>2</b>} active>more</ItemRow>);
    expect(find("li.ui-item-row--active")!.dataset.docId).toBe("a");
    expect(find(".ui-item-meta")!.textContent).toBe("Austen");
    expect(container.querySelectorAll("button")).toHaveLength(1);
    click(".ui-item-title button");
    expect(onOpen).toHaveBeenCalledOnce();
  });
  it("is one button with onPick, and leaves out an empty quiet line", () => {
    const onPick = vi.fn();
    show(<ItemRow title="Emma" onPick={onPick} />);
    expect(find("li")).toBeNull();
    expect(find(".ui-item-meta")).toBeNull();
    click("button.ui-item-row");
    expect(onPick).toHaveBeenCalledOnce();
  });
  it("ItemText is plain text without onOpen", () => {
    show(<ItemText title="Emma" tip="The whole title" />);
    expect(find("button")).toBeNull();
    expect(find(".ui-item-title")!.title).toBe("The whole title");
  });
});

describe("ButtonRow, ModalFooter", () => {
  it("puts `start` at the other end, and nothing there when it is false", () => {
    show(<ButtonRow align="end" start={<Button>Delete</Button>}><Button>Save</Button></ButtonRow>);
    expect(find(".ui-button-row--end > .ui-button-row-start")!.textContent).toBe("Delete");
    show(<ModalFooter start={false}><Button>Save</Button></ModalFooter>);
    expect(find(".ui-button-row-start")).toBeNull();
    expect(find(".ui-modal-footer.ui-button-row--end")).not.toBeNull();
  });
});

describe("InlineConfirm", () => {
  it("asks as a named alertdialog; each button does its own thing", () => {
    const yes = vi.fn();
    const no = vi.fn();
    show(<InlineConfirm label="Delete Emma" confirmLabel="Delete" onConfirm={yes} onCancel={no}>Sure?</InlineConfirm>);
    expect(find('[role="alertdialog"]')!.getAttribute("aria-label")).toBe("Delete Emma");
    click('[data-confirm="no"]');
    expect([yes.mock.calls.length, no.mock.calls.length]).toEqual([0, 1]);
    click('[data-confirm="yes"]');
    expect(yes).toHaveBeenCalledOnce();
  });
  it("as a block: the main button last, red only when something is lost, focus on the way out", () => {
    const props = { label: "x", layout: "block", confirmLabel: "Do it", onConfirm: () => {}, onCancel: () => {} } as const;
    show(<InlineConfirm {...props} focusCancel disabled>Text</InlineConfirm>);
    expect([...container.querySelectorAll("button")].map((b) => b.dataset.confirm)).toEqual(["no", "yes"]);
    expect(find(".ui-button--danger")!.hasAttribute("disabled")).toBe(true);
    expect(document.activeElement).toBe(find('[data-confirm="no"]'));
    show(<InlineConfirm {...props} tone="normal">Text</InlineConfirm>);
    expect(find('[data-confirm="yes"]')!.className).toContain("ui-button--primary");
  });
});

describe("ActionBar, Surface", () => {
  it("is a toolbar, or a group while it asks", () => {
    show(<ActionBar label="Selection" text="3 selected" note="40 MB"><Button>Go</Button></ActionBar>);
    expect(find('[role="toolbar"]')!.textContent).toBe("3 selected · 40 MBGo");
    show(<ActionBar asking label="Confirm" text="Delete?"><Button>Go</Button></ActionBar>);
    expect(find('[role="group"]')!.getAttribute("aria-label")).toBe("Confirm");
  });
  it("Surface only changes the colours when it is dark", () => {
    show(<Surface as="section" className="mine">x</Surface>);
    expect(find("section")!.className).toBe("mine");
    show(<Surface dark>x</Surface>);
    expect(find("div.ui-surface-dark")).not.toBeNull();
  });
});
