## Containers

![](embed:Containers)

### The browser tier

The **Desktop Reader** is a React SPA served as static files by the API
container itself — there is no separate web server. Its player classes are
deliberately framework-free; only `PlayerContext` is allowed to touch
React, which is what lets the playback engine, prefetcher and highlighter
be unit-tested without a DOM.

### The orchestrator

The **API** is the only container that talks to everything else. It owns
ingestion, the synthesis scheduler, GPU arbitration, the library, exports
and the SSE fan-out. It is a single process: the scheduler and the engine
manager are asyncio tasks inside it, not separate services. For a single
user on a single box, an external queue or worker fleet would be
infrastructure without a problem to solve — the scheduler's design (ADR 3)
is what makes that safe.

### The engines

Two engines, each speaking one shared HTTP contract implemented once
(ADR 1). Kokoro runs by default, as a single container -- the pool-aware
code behind it (ADR 11) supports several replicas but is dormant against
a pool of one. Qwen3-TTS is started on demand and, being non-coresident,
has the GPU to itself while resident. Chatterbox and Hume TADA (voice
cloning) were removed on 2026-09-28.

### The stores

Four, with a clear division: **SQLite** holds what the filesystem cannot
express (job state, attempt counts, queue order, soft-delete timestamps),
the **Document & Audio Store** holds everything large, the **Model & Voice
Cache** is shared by every engine, and the **Library Folder** is the user's
own directory of books, which the app reads and imports but does not own.
