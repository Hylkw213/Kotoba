# 46. Parts keep the voice they were heard in

Date: 2026-12-21

## Status

Accepted

## Summary

When a book gets another voice of the same voice model, the parts before the
listener's place keep the old one. Their audio is hard-linked into the new
voice's folder, so everything that plays a book still reads one folder.

## Context

A voice change used to make the whole book again (#161), also the hours already
heard. Players, exports, downloads and the phone all read a book from one
folder, `audio/<engine>/<voice>/<speed>/`.

## Decision

- **Links, not lookups.** A kept part is linked into the current voice's folder;
  its sidecar says which voice made it. No player has to know about voices.
- **`audio/mix.json`** lists the kept parts, and the ones still being made in
  another voice (`pending`). It changes only under the audio delete lock, and a
  voice change holds `mixed_voices.lock`.
- **The current voice's own audio of a kept part** waits in speed folder `0.0`,
  so going back to one voice doesn't make it again.
- **One voice model per book.** Another model reads the whole book: sample rates,
  timings and sound differ too much.
- **One volume.** Each voice gets a fixed gain towards -24 LUFS, written in the
  Opus header, so nothing is encoded again.
- **On by default**, one app-wide setting that counts from the next change. A
  book already mixed is changed in its Voice panel.
- **Exports** take the book as it plays, or one voice. The second makes missing
  parts beside the kept ones and leaves the book as it is.
- **Unused audio** is everything the current folder doesn't link to, so other
  voices can be deleted without touching what is heard.

## Consequences

- File systems without hard links get copies and use more space.
- Sizes count each file once, however many folders link to it.
- Going back to an earlier voice after its unused audio is gone makes it again.
- A phone keeps what it downloaded; parts given another voice later are only
  heard there after downloading again.
- Voices per character could use the same links, but are not built.
