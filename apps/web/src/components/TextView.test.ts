import { describe, expect, it } from "vitest";
import type { WordTiming } from "../api/types";
import { buildSentenceSegments, skippableLabelText } from "./TextView";

function word(w: Partial<WordTiming> & Pick<WordTiming, "char_start" | "char_end" | "w">): WordTiming {
  return { s: 0, e: 0, ...w } as WordTiming;
}

/** Builds a `WordTiming` by locating `text` inside `blockText` (so tests
 * don't have to hand-count character offsets). */
function wordAt(blockText: string, text: string, occurrence = 0): WordTiming {
  let idx = -1;
  for (let i = 0; i <= occurrence; i++) {
    idx = blockText.indexOf(text, idx + 1);
    if (idx === -1) throw new Error(`"${text}" (occurrence ${occurrence}) not found in blockText`);
  }
  return word({ char_start: idx, char_end: idx + text.length, w: text });
}

describe("buildSentenceSegments", () => {
  it("splits a sentence into word spans with plain-text gaps between them", () => {
    const blockText = "When they finally returned in 2012.";
    const words: WordTiming[] = [
      wordAt(blockText, "When"),
      wordAt(blockText, "they"),
      wordAt(blockText, "2012"),
    ];
    const segments = buildSentenceSegments(
      blockText,
      0,
      { char_start: 0, char_end: blockText.length },
      0,
      words,
    );
    expect(segments.map((s) => s.text).join("")).toBe(blockText);
    expect(segments.filter((s) => s.wordIndex !== null).map((s) => s.text)).toEqual(["When", "they", "2012"]);
  });

  it("clamps a malformed/overlapping word span instead of duplicating already-emitted text", () => {
    // Reproduces a real bug observed live against Chatterbox: the forced
    // aligner's interpolation for a vocabulary-filtered word ("2012") in
    // `engines/common/align.py` produced a spurious extra entry re-spanning
    // several already-consumed words ("2012, the whole town gathered to
    // hear the story. ", starting back at the same char_start as "2012"
    // itself) — with no clamping this caused the rendered sentence to show
    // "2012 2012, the whole town gathered to hear the story.the whole..."
    // (the tail duplicated). Text/offsets below mirror the real payload.
    const blockText = "When they finally returned in 2012, the whole town gathered to hear the story.";
    const words: WordTiming[] = [
      wordAt(blockText, "When"),
      wordAt(blockText, "they"),
      wordAt(blockText, "finally"),
      wordAt(blockText, "returned"),
      wordAt(blockText, "in", 1), // occurrence 0 is inside "finally"
      wordAt(blockText, "2012"),
      // Malformed: char_start goes BACKWARD to overlap "2012" and runs
      // through several words that already have their own entries below.
      word({ char_start: blockText.indexOf("2012"), char_end: blockText.indexOf("story.") + "story. ".length, w: "2012, the whole town gathered to hear the story. " }),
      wordAt(blockText, "the", 1),
      wordAt(blockText, "whole"),
    ];
    const segments = buildSentenceSegments(
      blockText,
      0,
      { char_start: 0, char_end: blockText.length },
      0,
      words,
    );
    // No character of the source text is ever emitted twice, and nothing
    // is dropped — reconstructing the segments reproduces the sentence
    // exactly once, regardless of the malformed entry's backward overlap
    // (without clamping this joined string contained a duplicated tail:
    // "...2012 2012, the whole town gathered to hear the story.the whole...").
    const joined = segments.map((s) => s.text).join("");
    expect(joined).toBe(blockText);
    // The clean words before the malformed entry ("When"/"they"/"finally"/
    // "returned"/"in"/"2012") still get their own untouched spans.
    const wordIndices = segments.filter((s) => s.wordIndex !== null).map((s) => s.wordIndex);
    expect(wordIndices.slice(0, 6)).toEqual([0, 1, 2, 3, 4, 5]);
  });
});

describe("skippableLabelText", () => {
  it("labels 'metadata' as 'FRONT MATTER', with a shouted '(SKIPPED)' suffix when skipped", () => {
    expect(skippableLabelText("metadata", false)).toBe("FRONT MATTER");
    expect(skippableLabelText("metadata", true)).toBe("FRONT MATTER (SKIPPED)");
  });

  it("labels other skippable kinds with the raw kind name and a lowercase '(skipped)' suffix", () => {
    expect(skippableLabelText("footnote", false)).toBe("footnote");
    expect(skippableLabelText("footnote", true)).toBe("footnote (skipped)");
    expect(skippableLabelText("reference", true)).toBe("references (skipped)");
    expect(skippableLabelText("caption", true)).toBe("caption (skipped)");
    expect(skippableLabelText("table", true)).toBe("table (skipped)");
    expect(skippableLabelText("image", false)).toBe("image");
    expect(skippableLabelText("image", true)).toBe("image (skipped)");
  });
});
