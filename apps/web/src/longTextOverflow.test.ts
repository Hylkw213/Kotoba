// @vitest-environment node
/// <reference types="node" />
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

/** The declarations of `selector` in `file`. */
function rule(file: string, selector: string): string {
  const css = readFileSync(resolve(process.cwd(), file), "utf8");
  return new RegExp(`(?:^|\\n)\\${selector}\\s*\\{([^}]*)\\}`).exec(css)?.[1] ?? "";
}

describe("long text in a small space", () => {
  it("scrolls Listen mode instead of growing over the top bar", () => {
    const view = rule("src/styles/listenView.css", ".listen-view");
    expect(view).toMatch(/overflow-y:\s*auto/);
    expect(view).toMatch(/justify-content:\s*safe center/); // else the top can't be scrolled to
  });

  it("wraps a long link in a bookmark's note", () => {
    expect(rule("src/bookmarks.css", ".bookmark-row-note")).toMatch(/overflow-wrap:\s*anywhere/);
  });
});
