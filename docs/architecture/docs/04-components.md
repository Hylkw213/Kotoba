## Components

### Inside the API

![](embed:ApiComponents)

That view is honest but dense. Two narrower ones are easier to follow:

![](embed:ApiSynthesisPath)

![](embed:ApiIngestionPath)

The two pieces worth understanding first are the **Synthesis Scheduler**
and the **Engine Manager**. The scheduler decides *what* should be
synthesized, from a queue it recomputes every tick rather than stores
(ADR 3). The engine manager decides *whether and where* it may run, under
the three stacked GPU policies (ADR 10) and across the engine pool
(ADR 11) — currently a pool of one Kokoro container, since the
multi-replica deployment was removed while the pool-aware code stays.
Everything else in the container is ingestion, caching, the library
lifecycle, or the HTTP surface over those.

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

Everything except the backend is shared by all four engines. The contract
server owns the load/unload lifecycle, the idle watchdog, and the two-lock
concurrency scheme that overlaps one request's phonemization with another's
GPU work (ADR 5). The guard sits between the server and the backend,
bounding every attempt (ADR 6).
