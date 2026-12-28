## Components

### Inside the API

![](embed:ApiComponents)

That view is honest but dense. Two narrower ones are easier to follow:

![](embed:ApiSynthesisPath)

![](embed:ApiIngestionPath)

The two pieces worth understanding first are the **Synthesis Scheduler**
and the **Engine Manager**. The scheduler decides *what* should be
synthesized, from a queue it recomputes every tick rather than stores
(ADR 3). The engine manager decides *whether and where* it may run: which
process of the engine's pool, and whether there is VRAM for it (ADR 10,
without the GPU mode that ADR 35 removed). The **Engine Scaler** decides how
many processes that pool should have (ADR 36).
Everything else in the container is ingestion, caching, the library
lifecycle, or the HTTP surface over those.

### Language learning

![](embed:ApiLearning)

Everything for reading in a language one is learning (ADR 53) is in
`services/learning/`. **Learning Editions** makes the text that stands beside
the book. Its models take gigabytes, so each job runs in a process that ends
with it. **Words & Dictionaries** answers a click on a word. It runs in the
api itself, because the desktop, the phone and the Anki export have to agree
on what a word is.

### Inside the reader

![](embed:ReaderComponents)

Playback is four framework-free classes and one React file. The
`MediaElementEngine` plays through a real `<audio>` element fed by
MediaSource, which is what gives speed changes the browser's own
pitch-preserving stretcher (ADR 9). The `Prefetcher` keeps about three
chunks ahead and delivers them in document order regardless of the order
the network returns them. The `Highlighter` is an rAF loop doing a binary
search over word timings in one shared coordinate space (ADR 12). The
`MediaSessionController` exists for a subtle reason recorded in the
CHANGELOG: a browser only grants an OS media session to a page playing
genuinely non-silent media through a real element, so it plays an
inaudible-but-not-digitally-silent anchor tone in lockstep with playback.

### Inside an engine

![](embed:EngineComponents)

The view shows Kokoro. Everything except the backend is shared by all four
engines. The contract
server owns the load/unload lifecycle, the idle watchdog, and the two-lock
concurrency scheme that overlaps one request's phonemization with another's
GPU work (ADR 5). The guard sits between the server and the backend,
bounding every attempt (ADR 6). Kokoro and Kitten predict how long each sound
lasts, and `spoken_words` turns that into the times of the words. Zonos 3 and
VoxCPM2 don't, so they share an aligner, which listens to each take to find
them (ADR 38).
