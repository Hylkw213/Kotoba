## Containers

![](embed:Containers)

"Container" is the C4 word for a part that runs on its own. In the desktop
app these are ordinary processes, without Docker (ADR 28). Only the
developer route (`just up`) runs them as Docker containers.

### The desktop app

The **Desktop App** is the Electron main process. It starts the api, opens the
window once that answers, starts the engines after that (ADR 56), and stops
them all when the window closes. The window loads
`kotoba://app`, which the main process answers itself: the web files from
disk, and `/api/*` by passing it on to the api with the launch token
(ADR 30).

### The browser tier

The **Desktop Reader** is a React SPA. The desktop app serves its files; with
`just up` the API does, so there is no separate web server either way. Its player classes are
deliberately framework-free; only `PlayerContext` is allowed to touch
React, which is what lets the playback engine, prefetcher and highlighter
be unit-tested without a DOM.

### The orchestrator

The **API** is the part that talks to everything else. It owns
ingestion, the synthesis scheduler, GPU arbitration, the library, exports,
language learning and the SSE fan-out. It is a single process: the scheduler and the engine
manager are asyncio tasks inside it, not separate services. For a single
user on a single box, an external queue or worker fleet would be
infrastructure without a problem to solve — the scheduler's design (ADR 3)
is what makes that safe.

### The engines

Four, all speaking the shared HTTP contract, which is implemented once
(ADR 1). **Kokoro** is always on. **Kitten TTS**, **Zonos 3** and
**VoxCPM2** are voice models the user turns on, and each book is read by the
one chosen for it (ADR 38). VoxCPM2 needs a GPU. Windows has Kokoro only
(ADR 37).

Each engine is a process of its own. On a GPU the engine of the book being
prepared runs as a pool: the api decides how many processes there should be,
from the free VRAM, and the desktop app starts and stops them. They all work
on the same book (ADR 36). On a CPU there is one process per engine.

### The stores

Four, with a clear division: **SQLite** holds what the filesystem cannot
express (job state, attempt counts, queue order, soft-delete timestamps),
the **Document & Audio Store** holds everything large, the **Model & Voice
Cache** is shared by every engine and language learning, and the **Library Folder** is the user's
own directory of books, which the app reads and imports but does not own.
