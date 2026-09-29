# 9. Playback goes through a real media element, not hand-scheduled Web Audio

Date: 2026-09-23

## Status

Accepted

Supersedes the Web Audio scheduling half of ADR 8 for live playback.

## Context

The original player decoded each chunk to an `AudioBuffer` and scheduled an
`AudioBufferSourceNode` per chunk by hand, chaining them end to end. That
design forced playback speed to be done in JavaScript, and a spike
(`spikes/clientside-speed/`, removed 2026-09-29 once its finding was
folded in here) measured a WSOLA/soundtouch stretcher against ffmpeg's
`atempo`: in a real A/B it sounded warbly and robotic. A media element's
own `playbackRate` uses the browser's native stretcher — but only a media
element gets that.

## Decision

Playback runs through one `<audio>` element fed by one `MediaSource` and
one `SourceBuffer` in `'sequence'` mode, appending WebM/Opus segments in
document order. Speed is `element.playbackRate` and nothing else. The API
lazily remuxes each cached `.opus` to `.webm` with `-c:a copy` on first
request; `.opus` remains the canonical file that exports and the desktop
player read.

## Consequences

- Speed quality becomes the browser's problem, solved better than we could.
- An entire class of bug disappears structurally: the engine never
  schedules against a clock it can fall behind, so "a late chunk starts on
  top of the one still playing" has no equivalent here. A dry buffer stalls
  the element natively and resumes from exactly `currentTime`.
- All rate arithmetic is gone. `currentTime` advances in media time, so a
  word at 4.2s in the source is at 4.2s at every speed — nothing to
  rescale, and the `Prefetcher` no longer decodes or stretches anything.
- The cost is a second cached encoding per chunk and a dependency on MSE
  behaviour that jsdom cannot provide, so every DOM/MSE surface is injected
  for tests.

## Source

`apps/web/src/player/MediaElementEngine.ts`, `apps/web/src/player/Prefetcher.ts`.
The spike that informed this (`spikes/clientside-speed/FINDINGS.md`) was
removed 2026-09-29; its finding is captured above.
