// @vitest-environment node
/// <reference types="node" />
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";

const css = readFileSync(resolve(process.cwd(), "src/styles/storage.css"), "utf8");

// jsdom doesn't lay out: the rules the narrow Storage table rests on.
describe("the Storage table on a narrow page", () => {
  const narrow = css.slice(css.search(/@(container|media) \(max-width/));

  it("goes by the width of the page, as the sidebar takes part of the window", () => {
    expect(narrow).toMatch(/^@container \(max-width: 700px\)/);
    expect(/(?:^|\n)\.disk-tab\s*\{([^}]*)\}/.exec(css)?.[1]).toMatch(/container-type:\s*inline-size/);
  });

  it("hides the voice also for a book with more than one", () => {
    // As specific as `.disk-voice.mixed`, which sets a display of its own, and after it.
    expect(narrow).toMatch(/\.disk-row \.disk-voice[^{]*\{ display: none; \}/);
    expect(css.indexOf(".disk-voice.mixed")).toBeLessThan(css.indexOf(narrow));
  });
});
