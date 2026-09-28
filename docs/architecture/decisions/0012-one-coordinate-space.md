# 12. Blocks, sentences and chunks share one global character coordinate space

Date: 2026-09-12

## Status

Accepted

## Context

Highlighting has to answer, sixty times a second, "which sentence and which
word is being spoken" — mapping from a position in decoded audio back to a
span of text that was chunked, normalized and synthesized through several
stages. Every stage boundary is an opportunity for coordinates to disagree.

## Decision

One coordinate space, pinned down in `textpipe/types.py` and restated in
the client's `Highlighter`: `Block`, `Sentence` and `Chunk` offsets are all
into the *global document text* — every block's text concatenated in
reading order, joined by `\n\n`. Word timings are the one exception and are
chunk-relative, so `globalOffset = chunk.char_start + word.char_start`.
Normalization spans are relative to their own chunk's text.

## Consequences

- Highlighting is a binary search, not a synchronization problem.
- Sentences, chunks and blocks can be compared and sorted directly with no
  conversion helpers anywhere.
- The convention is load-bearing across a language boundary (Python
  pipeline, TypeScript player), so it is documented in both, and the one
  genuinely different space — engine timings over *normalized* text — gets
  its own mapping module rather than an ad-hoc fix-up at the call site.

## Source

`packages/textpipe/textpipe/types.py`, `apps/web/src/player/Highlighter.ts`,
`apps/api/app/services/timings.py`
