## How it works

### Ingestion

![](embed:Ingestion)

Extraction runs `textpipe` in a spawned worker process, so a slow PDF never
blocks the event loop; progress crosses back to the loop over an explicit
queue-and-drain-thread bridge (ADR 13). The pipeline itself is pure,
CPU-only Python with golden tests, so it can be worked on without running
anything else.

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

The other use of the engine pool. Queued books are prepared **one at a
time**, in the order the user set (ADR 18), and every engine process works on
that book: they take different chunks of it, never the same one (ADR 36).
That holds across voice models too: only the engine of the book being
prepared is offered queued books.

The book that is playing is separate. The first process of its engine makes
its audio, ahead of any queued work, and the others leave it alone.
