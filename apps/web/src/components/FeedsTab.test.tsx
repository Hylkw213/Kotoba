import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api/client";
import type { Document, Feed, FeedItem } from "../api/types";
import { useReaderStore } from "../store/reader";
import { FeedsTab } from "./FeedsTab";

const FEED = { id: "f1", url: "https://e.com/feed", title: "Example", added_at: "2026-12-01", item_count: 1 } as Feed;
const ITEM = { id: "i1", url: "https://e.com/a", title: "An article", summary: "About it", document_id: null } as FeedItem;
const DOC = { id: "doc-1", title: "An article" } as Document;

describe("FeedsTab", () => {
  let el: HTMLDivElement;
  let root: Root;
  const onSelect = vi.fn();

  beforeEach(async () => {
    onSelect.mockClear();
    useReaderStore.setState({ documents: [] });
    vi.spyOn(api, "listFeeds").mockResolvedValue([FEED]);
    vi.spyOn(api, "listFeedItems").mockResolvedValue([ITEM]);
    el = document.createElement("div");
    root = createRoot(el);
    await act(async () => root.render(<FeedsTab onSelect={onSelect} />));
  });
  afterEach(() => {
    act(() => root.unmount());
    vi.restoreAllMocks();
  });

  const button = (text: string) => [...el.querySelectorAll("button")].find((b) => b.textContent === text)!;

  it("lists items without making documents", () => {
    expect(el.textContent).toContain("An article");
    expect(button("Listen")).toBeTruthy();
    expect(useReaderStore.getState().documents).toEqual([]);
  });

  it("Save makes a document and stays; Listen opens it", async () => {
    const make = vi.spyOn(api, "createDocumentFromFeedItem").mockResolvedValue(DOC);
    await act(async () => button("Save").click());
    expect(make).toHaveBeenCalledWith("f1", "i1");
    expect(onSelect).not.toHaveBeenCalled();
    expect(useReaderStore.getState().documents).toEqual([DOC]);
    act(() => button("Open").click());
    expect(onSelect).toHaveBeenCalledWith("doc-1");
  });

  it("shows why an article can't be read next to it", async () => {
    vi.spyOn(api, "createDocumentFromFeedItem").mockRejectedValue(new api.ApiError(422, "Behind a paywall."));
    await act(async () => button("Listen").click());
    expect(el.querySelector(".feeds-item [role=alert]")!.textContent).toBe("Behind a paywall.");
    expect(onSelect).not.toHaveBeenCalled();
  });
});
