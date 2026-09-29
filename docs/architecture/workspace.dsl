# Kotoba (Local Speechify) -- C4 architecture model.
#
# Rendered with `just diagrams` (structurizr/structurizr local, see
# README.md). The prose sections live in ./docs, the decision records in
# ./decisions -- both are pulled into the published workspace below.
#
# Keeping this in sync: this file describes structure that is enforced or
# documented elsewhere (docker-compose.yml, apps/api/app/engines.yaml,
# CLAUDE.md, each module's own docstring). When one of those changes shape
# -- a new container, a new engine, a service that starts talking to
# something new -- update the model here in the same change.

workspace "Kotoba" "A fully local Speechify: PDF/EPUB in, streamed audiobook with word-level highlighting out, on your own GPU." {

    !identifiers hierarchical

    configuration {
        scope softwaresystem
    }

    # `structurizr inspect` wants a technology on every relationship. Every
    # relationship that crosses a container boundary has one. The rule is
    # switched off for the rest -- in-process calls between components of
    # the SAME container, where the technology is just the container's own
    # and 60-odd "[Python call]" labels would only crowd the diagrams.
    properties {
        "structurizr.inspection.model.relationship.technology" "ignore"
    }

    model {
        reader = person "Reader" "Single user, at a computer. The app assumes exactly one of them -- no auth, all ports bound to 127.0.0.1."

        koreader = softwareSystem "KOReader (Kindle)" "Third-party e-reader. Shares the same library folder and leaves a .sdr/metadata.<ext>.lua position sidecar beside each book it opens." {
            tags "External"
        }

        huggingface = softwareSystem "Hugging Face Hub" "Source of every model weight (TTS checkpoints, the wav2vec2 forced aligner). Contacted at image-build and `just models` time only -- HF_HUB_OFFLINE=1 afterwards means inference makes no network call." {
            tags "External"
        }

        kotoba = softwareSystem "Kotoba (Local Speechify)" "Turns a PDF or EPUB into a streamed, word-highlighted audiobook using TTS models running on the local GPU." {

            # -- Browser tier -------------------------------------------

            spa = container "Desktop Reader" "The full reader: library grid, text view with word-level highlighting, player bar, generation queue, settings. Served as static files by the API container." "React 18 + TypeScript + Vite" {
                tags "Browser"

                apiClient = component "API Client" "Typed fetch wrapper over the REST surface; raises ApiError on non-2xx so callers share one failure shape." "TypeScript"
                sseClient = component "SSE Client" "Subscribes to GET /api/events and GET /api/docs/{id}/events; reconnects on drop." "TypeScript / EventSource"
                playerContext = component "PlayerContext" "The only React-aware part of the player. Wires the framework-free engine/prefetcher/highlighter classes to the zustand stores and exposes usePlayer() to the UI." "React"
                mediaEngine = component "MediaElementEngine" "MediaSource-backed playback: one <audio>, one MediaSource, one SourceBuffer fed WebM/Opus segments in 'sequence' mode. Speed is element.playbackRate -- the browser's own pitch-preserving stretcher." "TypeScript / MSE"
                prefetcher = component "Prefetcher" "Keeps ~3 chunks buffered ahead of the playhead; fetches .webm + .json and delivers them in document order regardless of network completion order." "TypeScript"
                highlighter = component "Highlighter" "rAF loop: playhead -> current chunk -> binary search in that chunk's word timings -> {sentenceId, wordIndex}." "TypeScript"
                mediaSession = component "Media Session Controller" "Owns a hidden looping 'anchor' <audio> playing an inaudible-but-not-digitally-silent tone, which is what actually earns the page an OS media session (headset, media keys, MPRIS)." "TypeScript / Media Session API"
                stores = component "Reader & Audio Stores" "zustand state: open document, chunk readiness, word timings, playback position. Never talks to the network itself." "TypeScript / zustand"
                ui = component "UI Components" "Library grid, TextView, PlayerBar, GenerationPanel, ExportDialog, SettingsDialog, Trash." "React"
            }

            # -- Server tier --------------------------------------------

            api = container "API" "The orchestrator: ingestion, the synthesis scheduler, GPU arbitration, the library, exports, and the SSE fan-out. Also serves the built SPA." "FastAPI / Python 3.12 / uvicorn" {

                group "HTTP surface" {
                    documentsRouter = component "Documents API" "Upload, re-extract, text/chunks, per-document settings and skip toggles, reading position, cover, soft delete and restore." "FastAPI router"
                    audioRouter = component "Audio API" "Serves a chunk's .opus/.webm/.json, accepts priority synthesis requests, pauses/resumes the playing mark." "FastAPI router"
                    enginesRouter = component "Engines & GPU API" "Engine catalog with live status, load/unload, voice upload and preview, GET /api/gpu (the governor's live numbers)." "FastAPI router"
                    exportsRouter = component "Exports API" "Starts, lists, cancels and deletes M4B/MP3 exports; job polling." "FastAPI router"
                    settingsRouter = component "Settings API" "App-level defaults for new documents, plus the live gpu_mode and VRAM reserve switches." "FastAPI router"
                    libraryRouter = component "Library API" "Folder sync and the Generate-all / Stop-all batch toggle." "FastAPI router"
                    generationRouter = component "Generation Queue API" "Read, enqueue, dequeue and reorder the explicit background-generation queue." "FastAPI router"
                    eventsRouter = component "Events API (SSE)" "GET /api/events and GET /api/docs/{id}/events -- text/event-stream with a keepalive comment every 15s." "FastAPI router"
                    spaHost = component "SPA Host" "Mounts /assets and falls back to index.html for any non-/api path, so a hard reload of a client-side route works." "Starlette StaticFiles"
                }

                group "Orchestration" {
                    scheduler = component "Synthesis Scheduler" "One asyncio task per engine-pool INSTANCE, pulling from a queue DERIVED every tick from documents + chunk_audio + the on-disk cache -- never persisted, so nothing is lost or corrupted on restart. Tiers: priority requests, forward-fill from the reading position, exports, then queued books by queue_position." "Python / asyncio"
                    engineManager = component "Engine Manager" "The API's client to the engine contract, plus GPU arbitration under one lock: polls health/info/voices every 10s, unloads other non-coresident engines before a load, retries transient synthesis failures, owns gpu_mode, and runs the VRAM governor (admission control + LRU pressure shedding)." "Python / httpx"
                    vramReader = component "VRAM Reader" "Reads whole-card VRAM from host sysfs (/sys/class/drm/card*/device/mem_info_vram_*) -- so the governor sees the compositor and any game on the card, not just this app's engines. Returns None and disables the governor where that sysfs isn't readable." "Python"
                    generationQueue = component "Generation Queue" "The one owner of documents.queue_position, maintaining the invariant background_synthesis=1 <=> queue_position IS NOT NULL. Replaced an implicit, racy most-recently-touched order." "Python"
                    eventBus = component "Event Bus" "In-process pub/sub fanned out to per-subscriber asyncio queues on a doc:<id> or global topic; the only path from a background task to a connected browser." "Python / asyncio"
                }

                group "Ingestion" {
                    extraction = component "Extraction Service" "Runs the textpipe pipeline in a ProcessPoolExecutor (spawn context) so a slow PDF never blocks the event loop; bridges the worker's sync progress callback back to the loop via a Manager queue and a drain thread." "Python / multiprocessing"
                    textpipe = component "textpipe" "Pure-Python, CPU-only: PDF/EPUB -> extract -> OCR if needed -> layout classification -> chapter detection -> block assembly -> sentences -> TTS-ready chunks, with covers and images. No I/O beyond the files it is handed." "Python library (packages/textpipe)"
                }

                group "Audio & export" {
                    audioStore = component "Audio Store" "Owns the cache layout and its bookkeeping. status() is the scheduler's ground truth and trusts the on-disk sidecar's text_hash, NOT the chunk_audio table -- which can be stale after a crash mid-synthesis. Stores 1.0x audio only (the player applies speed itself) and lazily remuxes .opus to .webm for MediaSource." "Python / ffmpeg"
                    exportService = component "Export Service" "Assembles a whole document into an M4B or MP3 with chapter markers, always at native 1.0x -- cheaper, lossless, and every audiobook player has its own speed control." "Python / ffmpeg"
                    timings = component "Timings" "Maps engine word timings (offsets into the NORMALIZED text the engine saw) back to the chunk's source text through textpipe's normalization span map." "Python"
                    progress = component "Progress Tracker" "Reusable unit-count + ETA tracking for long jobs; deliberately free of any app.* import." "Python"
                }

                group "Library & lifecycle" {
                    libraryScan = component "Library Scan" "Recursive walk of a plain host folder for PDF/EPUB -- no external catalog, no Calibre database. Validates every path resolves under the configured folder." "Python"
                    librarySync = component "Library Sync" "Turns scanned files into document rows, skipping anything already imported or explicitly ignored. Runs at startup in the background and on demand." "Python"
                    koreaderSidecar = component "KOReader Sidecar" "Parses KOReader's Lua/JSON sidecars and resolves an xpointer to one of this app's sentence ids; re-imports only on an mtime change or a resolver-version bump, so a position moved in-app is not clobbered." "Python"
                    readingProgress = component "Reading Progress" "Recomputes the 0..1 read fraction on every position write, so the library grid can show a bar per card without opening sixty chunks.json files." "Python"
                    trash = component "Trash Purge" "Hourly loop permanently deleting documents whose deleted_at is older than the retention window -- rows, directory, and for a library import the source file itself." "Python / asyncio"
                }

                group "Persistence" {
                    dbLayer = component "DB Layer" "Async SQLite access plus hand-written PRAGMA user_version migrations; schema.sql always holds the full CURRENT shape so a fresh database never replays history." "Python / aiosqlite"
                    config = component "Config & Engine Catalog" "Environment configuration and engines.yaml -- each engine's URL, replica URLs, coresident flag and default voice." "Python / YAML"
                }
            }

            kokoroPool = container "Kokoro Engine Pool" "Six independent Kokoro-82M containers. Small (<1GB VRAM), coresident, native word timings -- the default engine. It is a POOL because one process's own prepare/synth locks cap real concurrency at ~2 in-flight chunks no matter how many requests are fired at it." "Python 3.12 / FastAPI / PyTorch (ROCm) x6" {
                tags "Engine"

                contractServer = component "Contract Server" "The ONE implementation of /health /info /voices /load /unload /synthesize, shared by every engine. Owns load/unload lifecycle, the idle-unload watchdog, and concurrency: two locks, deliberately -- one for the CPU phase (G2P), one for the GPU phase -- so request B phonemizes while A holds the accelerator." "Python / FastAPI (engines/common/server.py)"
                backend = component "Engine Backend" "The per-engine implementation: load, prepare (CPU), synth (GPU), voices. The only file that knows about torch or the model library." "Python (engines/kokoro/engine.py)"
                guard = component "Hallucination Guard" "Rejects a synthesis attempt whose duration falls outside 1/60..1/6 s per character, or whose aligned words cover under 85% of the text, and retries with a fresh seed; returns the best attempt marked degraded rather than blocking the pipeline." "Python"
                aligner = component "Forced Aligner" "CTC forced alignment against wav2vec2-base-960h for engines with no native timings. Unused by Kokoro." "Python / transformers"
                voiceStore = component "Reference Voice Store" "Normalizes an uploaded clip to mono 24kHz WAV, validates 3-30s, stores it in the shared models volume. Cloning engines only." "Python / ffmpeg"
            }

            chatterbox = container "Chatterbox Engine" "Zero-shot voice cloning from a 5-10s reference clip. MIT, ~3.5GB VRAM, forced-aligned timings." "Python 3.12 / FastAPI / PyTorch (ROCm)" {
                tags "Engine"
            }

            qwen = container "Qwen3-TTS Engine" "Two preset voices. Apache-2.0, ~4.5GB VRAM, forced-aligned timings." "Python 3.12 / FastAPI / PyTorch (ROCm)" {
                tags "Engine"
            }

            tada = container "Hume TADA Engine" "Experimental, behind a Compose profile. As shipped it fails to load: its tokenizer defaults to a gated Llama repo. Confirmed not a ROCm issue." "Python 3.12 / FastAPI / PyTorch (ROCm)" {
                tags "Engine,Experimental"
            }

            db = container "Metadata Database" "documents, chunk_audio, jobs, settings, library_ignored. Holds every state the filesystem cannot express: job status, attempt counts, queue order, soft-delete timestamps." "SQLite (WAL)" {
                tags "Database"
            }

            docstore = container "Document & Audio Store" "Per document: the source file, text.json, chunks.json, extracted images, the cover, the audio cache keyed by (engine, voice, speed) with a word-timing sidecar per chunk, and finished exports." "Filesystem (bind mount)" {
                tags "Filesystem"
            }

            models = container "Model & Voice Cache" "The shared Hugging Face cache every engine mounts, plus user-uploaded reference clips." "Filesystem (bind mount)" {
                tags "Filesystem"
            }

            # Prose sections, ordered by filename.
            !docs docs

            # Decision records. The reasoning -- including what was tried
            # and abandoned -- has a longer shelf life than the diagrams.
            !adrs decisions

            library = container "Library Folder" "A plain folder of PDFs and EPUBs on the host, anywhere under the user's home. Auto-imported on a recursive walk -- the books stay the user's files, in their own layout." "Filesystem (bind mount)" {
                tags "Filesystem"
            }
        }

        # -- Relationships: people and external systems -----------------

        reader -> kotoba.spa "Uploads books, reads and listens" "HTTPS (localhost / tailnet)"
        reader -> koreader "Reads the same books on a Kindle"
        koreader -> kotoba.library "Leaves .sdr position sidecars beside each book" "Filesystem"
        kotoba.kokoroPool -> huggingface "Downloads weights at build / prefetch time only" "HTTPS"
        kotoba.chatterbox -> huggingface "Downloads weights at build / prefetch time only" "HTTPS"
        kotoba.qwen -> huggingface "Downloads weights at build / prefetch time only" "HTTPS"
        kotoba.tada -> huggingface "Downloads weights at build / prefetch time only" "HTTPS"

        # -- Relationships: container level ------------------------------

        kotoba.spa -> kotoba.api "Reads documents, streams chunk audio, subscribes to progress" "REST + SSE over HTTPS"

        kotoba.api -> kotoba.db "Reads and writes document, chunk-audio, job and settings rows" "SQL (aiosqlite)"
        kotoba.api -> kotoba.docstore "Writes extraction output, cached audio and exports" "Filesystem"
        kotoba.api -> kotoba.library "Scans for books, imports them, reads KOReader sidecars, deletes purged sources" "Filesystem"
        kotoba.api -> kotoba.kokoroPool "Loads, unloads and synthesizes chunks -- dispatched per replica" "HTTP/JSON"
        kotoba.api -> kotoba.chatterbox "Loads, unloads and synthesizes chunks" "HTTP/JSON"
        kotoba.api -> kotoba.qwen "Loads, unloads and synthesizes chunks" "HTTP/JSON"
        kotoba.api -> kotoba.tada "Loads, unloads and synthesizes chunks" "HTTP/JSON"

        kotoba.kokoroPool -> kotoba.models "Reads model weights" "Filesystem"
        kotoba.chatterbox -> kotoba.models "Reads weights; stores uploaded reference clips" "Filesystem"
        kotoba.qwen -> kotoba.models "Reads model weights" "Filesystem"
        kotoba.tada -> kotoba.models "Reads weights; stores uploaded reference clips" "Filesystem"

        # -- Relationships: desktop reader components --------------------

        kotoba.spa.ui -> kotoba.spa.stores "Renders"
        kotoba.spa.ui -> kotoba.spa.playerContext "Calls play / pause / seek / speed through usePlayer()"
        kotoba.spa.ui -> kotoba.spa.apiClient "Uploads, edits settings, manages the queue"
        kotoba.spa.playerContext -> kotoba.spa.mediaEngine "Drives playback"
        kotoba.spa.playerContext -> kotoba.spa.prefetcher "Retargets on seek; receives fetched chunks"
        kotoba.spa.playerContext -> kotoba.spa.highlighter "Starts / stops the highlight loop"
        kotoba.spa.playerContext -> kotoba.spa.mediaSession "Mirrors transport state to the OS"
        kotoba.spa.playerContext -> kotoba.spa.stores "Publishes readiness, timings and position"
        kotoba.spa.playerContext -> kotoba.spa.sseClient "Subscribes to this document's events"
        kotoba.spa.prefetcher -> kotoba.spa.mediaEngine "Appends segments in document order"
        kotoba.spa.prefetcher -> kotoba.spa.apiClient "Requests priority synthesis for chunks not yet ready"
        kotoba.spa.prefetcher -> kotoba.api "Fetches chunk .webm and word timings" "HTTPS"
        kotoba.spa.highlighter -> kotoba.spa.mediaEngine "Reads the playhead"
        kotoba.spa.highlighter -> kotoba.spa.stores "Writes the current sentence and word"
        kotoba.spa.apiClient -> kotoba.api "REST" "HTTPS"
        kotoba.spa.sseClient -> kotoba.api "Subscribes to progress events" "SSE"


        # -- Relationships: API components -------------------------------

        kotoba.spa -> kotoba.api.spaHost "Loads the bundle from" "HTTPS"
        kotoba.spa.apiClient -> kotoba.api.documentsRouter "Uploads and edits documents" "JSON/HTTPS"
        kotoba.spa.apiClient -> kotoba.api.enginesRouter "Reads engine status, uploads voices" "JSON/HTTPS"
        kotoba.spa.apiClient -> kotoba.api.settingsRouter "Reads and writes defaults and gpu_mode" "JSON/HTTPS"
        kotoba.spa.apiClient -> kotoba.api.generationRouter "Enqueues and reorders books" "JSON/HTTPS"
        kotoba.spa.apiClient -> kotoba.api.exportsRouter "Starts and polls exports" "JSON/HTTPS"
        kotoba.spa.apiClient -> kotoba.api.libraryRouter "Triggers a folder sync" "JSON/HTTPS"
        kotoba.spa.prefetcher -> kotoba.api.audioRouter "Fetches audio; requests priority" "HTTPS"
        kotoba.spa.sseClient -> kotoba.api.eventsRouter "Subscribes" "SSE"

        kotoba.api.documentsRouter -> kotoba.api.extraction "Queues extraction on upload and re-extract"
        kotoba.api.documentsRouter -> kotoba.api.readingProgress "Recomputes the read fraction on a position write"
        kotoba.api.documentsRouter -> kotoba.api.generationQueue "Routes the background_synthesis toggle through the queue's invariant"
        kotoba.api.documentsRouter -> kotoba.api.dbLayer "Reads and writes rows"
        kotoba.api.documentsRouter -> kotoba.docstore "Serves text, chunks, covers and images" "Filesystem"
        kotoba.api.documentsRouter -> kotoba.api.scheduler "Wakes it when settings change the active (engine, voice, speed)"

        kotoba.api.audioRouter -> kotoba.api.audioStore "Reads cached audio and readiness"
        kotoba.api.audioRouter -> kotoba.api.scheduler "Files priority requests; sets and clears the playing mark"
        kotoba.api.audioRouter -> kotoba.api.timings "Returns source-text-relative word timings"

        kotoba.api.enginesRouter -> kotoba.api.engineManager "Reads merged status; loads, unloads, proxies voice uploads"
        kotoba.api.settingsRouter -> kotoba.api.engineManager "Applies gpu_mode and the VRAM reserve immediately"
        kotoba.api.settingsRouter -> kotoba.api.dbLayer "Persists app-level defaults"
        kotoba.api.generationRouter -> kotoba.api.generationQueue "Reads and mutates the queue"
        kotoba.api.libraryRouter -> kotoba.api.librarySync "Runs a sync; toggles Generate-all"
        kotoba.api.exportsRouter -> kotoba.api.exportService "Starts and cancels export jobs"
        kotoba.api.eventsRouter -> kotoba.api.eventBus "Streams one subscriber queue as text/event-stream"

        kotoba.api.scheduler -> kotoba.api.engineManager "Acquires a named replica, then synthesizes on it"
        kotoba.api.scheduler -> kotoba.api.audioStore "Derives the queue from cache status; stores finished audio"
        kotoba.api.scheduler -> kotoba.api.generationQueue "Reads queue_position to rank queued books; reports completion"
        kotoba.api.scheduler -> kotoba.api.eventBus "Publishes chunk.ready / chunk.failed"
        kotoba.api.scheduler -> kotoba.api.dbLayer "Reads documents; writes chunk_audio state and attempts"

        kotoba.api.engineManager -> kotoba.api.vramReader "Reads whole-card usage every ~3s"
        kotoba.api.engineManager -> kotoba.api.config "Resolves each engine to a replica pool"
        kotoba.api.engineManager -> kotoba.api.eventBus "Publishes engine.status when the merged view changes"
        kotoba.api.engineManager -> kotoba.kokoroPool "GET /health /info /voices, POST /load /unload /synthesize" "HTTP/JSON"
        kotoba.api.engineManager -> kotoba.chatterbox "GET /health /info /voices, POST /load /unload /synthesize" "HTTP/JSON"
        kotoba.api.engineManager -> kotoba.qwen "GET /health /info /voices, POST /load /unload /synthesize" "HTTP/JSON"
        kotoba.api.engineManager -> kotoba.tada "GET /health /info /voices, POST /load /unload /synthesize" "HTTP/JSON"

        kotoba.api.extraction -> kotoba.api.textpipe "Runs the pipeline in a worker process"
        kotoba.api.extraction -> kotoba.docstore "Writes text.json, chunks.json, images, cover, extract.log" "Filesystem"
        kotoba.api.extraction -> kotoba.api.eventBus "Publishes extraction progress"
        kotoba.api.extraction -> kotoba.api.dbLayer "Updates the job and document status"
        kotoba.api.textpipe -> kotoba.library "Reads the source PDF / EPUB" "Filesystem"

        kotoba.api.audioStore -> kotoba.docstore "Owns the per-(engine, voice, speed) cache and its sidecars" "Filesystem"
        kotoba.api.audioStore -> kotoba.api.dbLayer "Maintains chunk_audio for the richer states"
        kotoba.api.exportService -> kotoba.api.audioStore "Synthesizes any missing chunk at 1.0x, then concatenates"
        kotoba.api.exportService -> kotoba.api.progress "Reports units and ETA"
        kotoba.api.exportService -> kotoba.docstore "Writes the finished .m4b / .mp3" "Filesystem"
        kotoba.api.exportService -> kotoba.api.eventBus "Publishes export progress"
        kotoba.api.timings -> kotoba.api.textpipe "Recomputes the normalization span map"

        kotoba.api.librarySync -> kotoba.api.libraryScan "Walks the configured folder"
        kotoba.api.librarySync -> kotoba.api.koreaderSidecar "Imports a changed .sdr position"
        kotoba.api.librarySync -> kotoba.api.extraction "Queues extraction for each newly imported book"
        kotoba.api.librarySync -> kotoba.api.dbLayer "Inserts documents; honours library_ignored"
        kotoba.api.libraryScan -> kotoba.library "Recursive walk for PDF / EPUB" "Filesystem"
        kotoba.api.koreaderSidecar -> kotoba.library "Reads .sdr/metadata.<ext>.lua" "Filesystem"
        kotoba.api.koreaderSidecar -> kotoba.api.readingProgress "Stores the resolved position"
        kotoba.api.readingProgress -> kotoba.api.dbLayer "Writes the 0..1 fraction onto the row"
        kotoba.api.trash -> kotoba.api.dbLayer "Deletes rows past the retention window"
        kotoba.api.trash -> kotoba.docstore "Removes the document directory" "Filesystem"
        kotoba.api.trash -> kotoba.library "Deletes a purged library book's source file" "Filesystem"
        kotoba.api.dbLayer -> kotoba.db "SQL" "aiosqlite"

        # -- Relationships: engine components ----------------------------

        kotoba.api.engineManager -> kotoba.kokoroPool.contractServer "Drives the engine contract" "HTTP/JSON"
        kotoba.kokoroPool.contractServer -> kotoba.kokoroPool.backend "Calls load / prepare / synth / voices"
        kotoba.kokoroPool.contractServer -> kotoba.kokoroPool.guard "Runs every attempt through the bounds check"
        kotoba.kokoroPool.contractServer -> kotoba.kokoroPool.voiceStore "Stores and lists reference clips"
        kotoba.kokoroPool.guard -> kotoba.kokoroPool.backend "Retries with a fresh seed on a bad attempt"
        kotoba.kokoroPool.backend -> kotoba.kokoroPool.aligner "Forced-aligns words where the model has no native timings"
        kotoba.kokoroPool.backend -> kotoba.models "Loads weights" "Filesystem"
        kotoba.kokoroPool.aligner -> kotoba.models "Loads wav2vec2-base-960h" "Filesystem"
        kotoba.kokoroPool.voiceStore -> kotoba.models "Writes normalized clips" "Filesystem"

        # -- Relationships: server push (SSE) ----------------------------
        # SSE is a push channel, so it is modelled as its own relationship
        # rather than reusing the browser's subscribe arrow -- the dynamic
        # views below need the direction data actually flows.

        kotoba.api -> kotoba.spa "Streams extraction progress, chunk readiness and engine status" "SSE"
        kotoba.api.eventBus -> kotoba.api.eventsRouter "Fans out to every matching subscriber queue"
        kotoba.api.eventsRouter -> kotoba.spa "Streams chunk.ready, job progress and engine.status" "SSE"
        kotoba.api.textpipe -> kotoba.docstore "Reads an uploaded source file" "Filesystem"

        # -- Deployment: production (arch-server) ------------------------

        production = deploymentEnvironment "Production" {
            laptop = deploymentNode "Laptop" "Editor and client only -- no GPU. Reaches the server over the tailnet." "Linux" {
                browser = deploymentNode "Web Browser" "Reaches the server over the tailnet; the SPA is served by the API container itself." "Firefox / Chromium" {
                    containerInstance kotoba.spa
                }
            }

            server = deploymentNode "arch-server" "The GPU box. Suspends rather than powers off -- a real power-off sometimes failed to come back over Wake-on-LAN, so suspend is the only way it goes down." "Arch Linux / Radeon RX 7900 XT (ROCm 7.2.4)" {
                compose = deploymentNode "Docker Compose" "Deployed from the laptop by pushing committed main straight into the server's clone over ssh -- the repo is private and the server has no GitHub key." "Docker Engine + Compose v2" {
                    apiNode = deploymentNode "api" "All ports bound to 127.0.0.1; single-user, no auth." "Container" {
                        containerInstance kotoba.api
                    }
                    kokoroNode = deploymentNode "engine-kokoro (x6)" "Replica 0 is the only one with a host port; the other five are reached over Compose DNS." "Container" {
                        containerInstance kotoba.kokoroPool
                    }
                    heavyNode = deploymentNode "heavy engines" "Not started by `just up` -- brought up individually, and only one is ever resident at a time." "Container" {
                        containerInstance kotoba.chatterbox
                        containerInstance kotoba.qwen
                        containerInstance kotoba.tada
                    }
                }
                volumes = deploymentNode "Bind mounts" "Survive `docker compose down` and any image rebuild." "Host filesystem" {
                    containerInstance kotoba.db
                    containerInstance kotoba.docstore
                    containerInstance kotoba.models
                    containerInstance kotoba.library
                }
            }

            laptop -> server "Deploys over ssh; syncs the library folder both ways" "Tailscale"
        }

        # -- Deployment: development -------------------------------------

        development = deploymentEnvironment "Development" {
            devLaptop = deploymentNode "Laptop" "EDITOR ONLY. This is enforced, not advised: `just test`/`contract`/`e2e` redirect themselves to the server, and a PreToolUse hook blocks bare pytest / vitest / docker compose up here." "Linux, no GPU" {
                tree = infrastructureNode "Working tree" "~/aldea/Kotoba -- edited here, executed nowhere. The only sanctioned local run is a single test file behind KOTOBA_FORCE_LOCAL=1." "git"
            }
            devServer = deploymentNode "arch-server" "Every test, contract run and engine workload happens here -- the laptop has no GPU and the API suite takes 10+ minutes on it." "Arch Linux / ROCm" {
                devCheckout = deploymentNode "Dev checkout" "~/aldea/Kotoba-dev -- the working tree, uncommitted edits included, mirrored here by `just remote <recipe>` and run on a SEPARATE port set from production." "rsync + just" {
                    devApi = deploymentNode "api (dev)" "Separate from the production stack on the same box -- different checkout, different ports." "Container" {
                        containerInstance kotoba.api
                    }
                    devEngine = deploymentNode "engine-kokoro (dev)" "One replica is enough for a test run; the full pool is a production concern." "Container" {
                        containerInstance kotoba.kokoroPool
                    }
                }
            }
            devLaptop.tree -> devServer.devCheckout "`just remote <recipe>` mirrors it here -- uncommitted edits included, .gitignore respected -- and runs the recipe there" "rsync over ssh"
        }
    }

    views {
        systemContext kotoba "SystemContext" "One user, one box, no cloud at inference time." {
            include *
            autolayout lr
        }

        container kotoba "Containers" "The browser tier, the orchestrator, four engine containers, and the four filesystem/database stores." {
            include *
            autolayout lr
        }

        component kotoba.api "ApiComponents" "Inside the orchestrator: the HTTP surface, the scheduler and GPU arbitration, ingestion, the audio cache, and the library lifecycle." {
            include *
            autolayout lr
        }

        component kotoba.api "ApiSynthesisPath" "The API narrowed to the synthesis path: what decides that a chunk needs audio, which replica gets the work, and who is told when it lands." {
            include kotoba.api.audioRouter kotoba.api.eventsRouter kotoba.api.scheduler kotoba.api.engineManager kotoba.api.vramReader kotoba.api.generationQueue kotoba.api.eventBus kotoba.api.audioStore kotoba.api.timings kotoba.api.dbLayer kotoba.api.config kotoba.spa kotoba.kokoroPool kotoba.db kotoba.docstore
            autolayout lr
        }

        component kotoba.api "ApiIngestionPath" "The API narrowed to ingestion: upload or folder import, through extraction, to a readable document." {
            include kotoba.api.documentsRouter kotoba.api.libraryRouter kotoba.api.extraction kotoba.api.textpipe kotoba.api.librarySync kotoba.api.libraryScan kotoba.api.koreaderSidecar kotoba.api.readingProgress kotoba.api.trash kotoba.api.eventBus kotoba.api.dbLayer kotoba.spa kotoba.db kotoba.docstore kotoba.library
            autolayout lr
        }

        component kotoba.spa "ReaderComponents" "Inside the desktop reader. The player classes are framework-free -- PlayerContext is the only file allowed to touch React." {
            include *
            autolayout lr
        }

        component kotoba.kokoroPool "EngineComponents" "Inside an engine container. Everything except the backend is shared by every engine." {
            include *
            autolayout lr
        }

        dynamic kotoba "Ingestion" "Upload to readable text. Extraction runs in a spawned worker process so a slow PDF never blocks the event loop." {
            reader -> kotoba.spa "Drops a PDF or EPUB onto the library"
            kotoba.spa -> kotoba.api "POST /api/docs with the file"
            kotoba.api -> kotoba.db "Inserts a document row and an extract job"
            kotoba.api -> kotoba.docstore "Stores the source, then writes text.json, chunks.json, images and a cover"
            kotoba.api -> kotoba.spa "Streams extraction progress, then status=ready"
            autolayout lr
        }

        dynamic kotoba "Playback" "Press play: audio is synthesized just ahead of the playhead and streamed as it lands. Nothing is synthesized merely because a book exists." {
            reader -> kotoba.spa "Presses play"
            kotoba.spa -> kotoba.api "Marks the document playing; requests priority synthesis at the playhead"
            kotoba.api -> kotoba.kokoroPool "Acquires the reserved replica, then POST /synthesize"
            kotoba.kokoroPool -> kotoba.models "Loads weights (cold start only)"
            kotoba.api -> kotoba.docstore "Writes the .opus and its word-timing sidecar"
            kotoba.api -> kotoba.spa "chunk.ready"
            kotoba.spa -> kotoba.api "Fetches the .webm remux and the timings, ~3 chunks ahead"
            autolayout lr
        }

        dynamic kotoba "BackgroundGeneration" "Generating whole books without anyone reading -- the other half of the pool, and the only other way the GPU is ever used." {
            reader -> kotoba.spa "Queues books with Generate / Generate all"
            kotoba.spa -> kotoba.api "POST /api/generation/queue"
            kotoba.api -> kotoba.db "Assigns each book a queue_position"
            kotoba.api -> kotoba.kokoroPool "Each background replica claims ONE queued book and drains only that book to 100%"
            kotoba.api -> kotoba.docstore "Caches every chunk, including the skipped ones"
            kotoba.api -> kotoba.spa "Live per-book coverage"
            autolayout lr
        }

        dynamic kotoba.api "SynthesisLoop" "One turn of the scheduler's loop, per engine-pool instance. The queue is recomputed here, not stored." {
            kotoba.api.scheduler -> kotoba.api.audioStore "Derives this tick's queue: chunks with no ready 1.0x cache for the doc's (engine, voice)"
            kotoba.api.scheduler -> kotoba.api.generationQueue "Ranks queued books by queue_position"
            kotoba.api.scheduler -> kotoba.api.engineManager "Acquires a named replica"
            kotoba.api.engineManager -> kotoba.api.vramReader "Checks whole-card VRAM before any cold load"
            kotoba.api.engineManager -> kotoba.kokoroPool "POST /load if needed, then POST /synthesize"
            kotoba.api.scheduler -> kotoba.api.audioStore "Hands back audio and timings"
            kotoba.api.audioStore -> kotoba.docstore "Writes the .opus and sidecar"
            kotoba.api.audioStore -> kotoba.api.dbLayer "Updates chunk_audio"
            kotoba.api.scheduler -> kotoba.api.eventBus "Publishes chunk.ready"
            kotoba.api.eventBus -> kotoba.api.eventsRouter "Fans out to every matching subscriber queue"
            kotoba.api.eventsRouter -> kotoba.spa "chunk.ready"
            autolayout lr
        }

        deployment kotoba "Production" "ProductionDeployment" "The GPU box on the tailnet, plus the two clients." {
            include *
            autolayout lr
        }

        deployment kotoba "Development" "DevelopmentDeployment" "The laptop edits; the server executes. Enforced by scripts/on-server.sh and a PreToolUse hook, not by convention." {
            include *
            autolayout lr
        }

        styles {
            element "Person" {
                shape Person
                background #4f6d7a
                color #ffffff
            }
            element "Software System" {
                background #2f4858
                color #ffffff
            }
            element "External" {
                background #8d99ae
                color #ffffff
            }
            element "Container" {
                background #33658a
                color #ffffff
            }
            element "Browser" {
                shape WebBrowser
                background #55868c
                color #ffffff
            }
            element "Engine" {
                background #86523f
                color #ffffff
            }
            element "Experimental" {
                background #a08060
                color #ffffff
                opacity 60
            }
            element "Database" {
                shape Cylinder
                background #4a6670
                color #ffffff
            }
            element "Filesystem" {
                shape Folder
                background #4a6670
                color #ffffff
            }
            element "Component" {
                background #5c93bb
                color #ffffff
            }
            element "Deployment Node" {
                background #ffffff
                color #2f4858
            }
        }

    }
}
