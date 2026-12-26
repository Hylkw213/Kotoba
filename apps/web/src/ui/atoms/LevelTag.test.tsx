import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { LevelTag } from "./LevelTag";

describe("LevelTag", () => {
  it("says the level in words and has its colour", () => {
    expect(renderToStaticMarkup(<LevelTag step={3} className="here">N3</LevelTag>)).toBe(
      '<span class="ui-level-tag ui-level-tag--3 here">N3</span>',
    );
  });
});
