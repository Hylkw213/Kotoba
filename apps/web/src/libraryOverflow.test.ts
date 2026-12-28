// @vitest-environment node
/// <reference types="node" />
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

describe("library page horizontal overflow", () => {
  it("clips the Continue row's gutter bleed so the page never scrolls sideways", () => {
    const css = readFileSync(resolve(process.cwd(), "src/styles/libraryPage.css"), "utf8");
    const block = /(?:^|\n)\.library-view\s*\{([^}]*)\}/.exec(css)?.[1] ?? "";
    expect(block).toMatch(/overflow-x:\s*hidden/);
  });
});
