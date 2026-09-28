## How it works

### Ingestion

![](embed:Ingestion)

Extraction runs `textpipe` in a spawned worker process, so a slow PDF never
blocks the event loop; progress crosses back to the loop over an explicit
queue-and-drain-thread bridge (ADR 13). The pipeline itself is pure,
CPU-only Python with golden tests, which is why it is the one part of the
system that can be developed on the laptop.

### Playback

![](embed:Playback)

Nothing is synthesized because a book exists, or because it was opened.
Audio is generated in exactly two situations: while a document is playing,
forward-filling ahead of the playhead, and for books the user explicitly
queued. What is generated stays cached, so replaying a passage is instant.

### The scheduler's loop

![](embed:SynthesisLoop)

One turn per engine-pool instance. The queue is derived here, not read —
which is why a restart, a crash mid-synthesis, or a voice change mid-book
all need no recovery path.

### Background generation

![](embed:BackgroundGeneration)

The other half of the replica pool. Replica 0 stays reserved for whatever
is playing; every other replica claims exactly one queued book and drains
only that book to completion (ADR 11), in the order the user set (ADR 18).
