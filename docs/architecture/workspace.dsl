# Kotoba -- C4 architecture model.
#
# Rendered with `just diagrams` (structurizr/structurizr local, see
# README.md). The prose sections live in ./docs, the decision records in
# ./decisions -- both are pulled into the published workspace below.
#
# Keeping this in sync: this file describes structure that is enforced or
# documented elsewhere (docker-compose.yml, apps/api/app/engines.yaml, apps/desktop,
# CLAUDE.md, each module's own docstring). When one of those changes shape
# -- a new container, a new engine, a service that starts talking to
# something new -- update the model here in the same change.

workspace "Kotoba" "A fully local audiobook reader: PDF/EPUB in, streamed audiobook with word-level highlighting out, on your own computer." {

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
        reader = person "Reader" "Single user, at a computer. The app assumes exactly one of them -- no accounts."

        koreader = softwareSystem "KOReader (Kindle)" "Third-party e-reader. Shares the same library folder and leaves a .sdr/metadata.<ext>.lua position sidecar beside each book it opens." {
            tags "External"
        }

        huggingface = softwareSystem "Hugging Face Hub" "Source of every model weight: the voices, and language learning's edition matcher and translator. Contacted once per model, to download it. Inference makes no network call." {
            tags "External"
        }

        dictionarySites = softwareSystem "Dictionary Sites" "mdbg.net (CC-CEDICT), edrdg.org (JMdict), wikdict.com and kaikki.org. Contacted once per dictionary, when the user downloads it for language learning (ADR 53). Looking up a word makes no network call." {
            tags "External"
        }

        kotoba = softwareSystem "Kotoba" "Turns a PDF or EPUB into a streamed, word-highlighted audiobook using TTS models running on the local GPU or CPU." {

            # -- Browser tier -------------------------------------------

            desktop = container "Desktop App" "Electron's main process. Starts the api and the engines as native processes when the window opens and stops them when it closes; serves kotoba://app to the window and passes /api on with the launch token (ADR 28, 30). Not used with `just up`." "Electron / Node.js (apps/desktop)"

            spa = container "Desktop Reader" "The full reader: library grid, text view with word-level highlighting, player bar, generation queue, settings. Its files are served by the desktop app, or by the API with `just up`." "React 18 + TypeScript + Vite" {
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
                    enginesRouter = component "Engines & GPU API" "Engine catalog with live status, loading, voice preview and voice management, GET /api/gpu (the governor's live numbers)." "FastAPI router"
                    exportsRouter = component "Exports API" "Starts, lists, cancels and deletes M4B/MP3 exports; job polling." "FastAPI router"
                    settingsRouter = component "Settings API" "App-level defaults for new documents, plus live switches such as the VRAM reserve and Pause all downloads." "FastAPI router"
                    libraryRouter = component "Library API" "Folder sync and the Generate-all / Stop-all batch toggle." "FastAPI router"
                    generationRouter = component "Generation Queue API" "Read, enqueue, dequeue and reorder the explicit background-generation queue." "FastAPI router"
                    learningRouter = component "Learning API" "A book's reference text and its corrections, word look-up, the word list, Anki export, and the downloads language learning needs." "FastAPI router"
                    eventsRouter = component "Events API (SSE)" "GET /api/events and GET /api/docs/{id}/events -- text/event-stream with a keepalive comment every 15s." "FastAPI router"
                    spaHost = component "SPA Host" "Mounts /assets and falls back to index.html for any non-/api path, so a hard reload of a client-side route works." "Starlette StaticFiles"
                }

                group "Orchestration" {
                    scheduler = component "Synthesis Scheduler" "One asyncio task per engine-pool INSTANCE, pulling from a queue DERIVED every tick from documents + chunk_audio + the on-disk cache -- never persisted, so nothing is lost or corrupted on restart. Tiers: priority requests, forward-fill from the reading position, exports, then queued books by queue_position." "Python / asyncio"
                    engineManager = component "Engine Manager" "The API's client to the engine contract, plus GPU arbitration under one lock: polls health/info/voices every 10s, unloads other non-coresident engines before a load, retries transient synthesis failures, unloads idle engines, and runs the VRAM governor (admission control + LRU pressure shedding)." "Python / httpx"
                    engineScaler = component "Engine Scaler" "Decides how many processes the engine of the book being prepared should have, from free VRAM, what held before and other programs on the card, or the number the user set (ADR 36). Only decides: the desktop app starts and stops them (ADR 54)." "Python / asyncio"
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

                group "Language learning" {
                    learningEditions = component "Learning Editions" "Keeps each learning book's reference text made and up to date: another edition matched sentence by sentence, or a machine translation. One heavy job at a time, in a process of its own, so its memory comes back and it can be stopped halfway (ADR 53)." "Python / multiprocessing"
                    learningWords = component "Words & Dictionaries" "Splits a sentence into words with base forms and readings, looks them up in offline dictionaries, finds the meaning a word has in its sentence, and keeps the word list." "Python / SQLite"
                }

                group "Persistence" {
                    dbLayer = component "DB Layer" "Async SQLite access plus hand-written PRAGMA user_version migrations; schema.sql always holds the full CURRENT shape so a fresh database never replays history." "Python / aiosqlite"
                    config = component "Config & Engine Catalog" "Environment configuration and engines.yaml -- each engine's URL, replica URLs, coresident flag and default voice." "Python / YAML"
                }
            }

            kokoroPool = container "Kokoro Engine Pool" "Kokoro-82M, the default engine, always on. One process, or on a GPU as many as the scaler asks for, all on the same book (ADR 36): one process alone leaves most of the GPU idle. Native word timings." "Python 3.12 / FastAPI / PyTorch (ROCm) or ONNX Runtime (CPU)" {
                tags "Engine"

                contractServer = component "Contract Server" "The ONE implementation of /health /info /voices /load /unload /synthesize, shared by every engine. Owns load/unload lifecycle, the idle-unload watchdog, and concurrency: two locks, deliberately -- one for the CPU phase (G2P), one for the GPU phase -- so request B phonemizes while A holds the accelerator." "Python / FastAPI (engines/common/server.py)"
                backend = component "Engine Backend" "The per-engine implementation: load, prepare (CPU), synth (GPU), voices. The only file that knows about torch or the model library." "Python (engines/kokoro/engine.py)"
                guard = component "Hallucination Guard" "Rejects a synthesis attempt whose duration falls outside 1/60..1/6 s per character, with under 80% of the expected words timed, or that a recognizer heard stop early, and retries with a fresh seed; returns the best attempt marked degraded rather than blocking the pipeline." "Python"
            }

            voiceModels = container "Optional Voice Model Engines" "Kitten TTS 2 (engines/kitten), Zonos 3 (engines/zonos) and VoxCPM2 (engines/voxcpm, GPU only): off until the user turns them on (ADR 38). Each is its own process, or a pool like Kokoro's while its book is prepared. Same contract server and guard as Kokoro; no native timings, so the shared word aligner (engines/common/align.py, faster-whisper base on the CPU) times each take and flags takes cut short." "Python 3.12 / FastAPI / PyTorch or ONNX Runtime" {
                tags "Engine"
            }

            db = container "Metadata Database" "Books and their audio state, jobs, settings, collections, bookmarks, listening sessions, and language learning's references and words. Holds every state the filesystem cannot express: job status, attempt counts, queue order, soft-delete timestamps." "SQLite (WAL)" {
                tags "Database"
            }

            docstore = container "Document & Audio Store" "Per document: the source file, text.json, chunks.json, extracted images, the cover, the audio cache keyed by (engine, voice, speed) with a word-timing sidecar per chunk, the reference text of a book being learned, and finished exports. Beside the documents: downloaded dictionaries and spoken word clips." "Filesystem" {
                tags "Filesystem"
            }

            models = container "Model Cache" "The Hugging Face cache the engines and language learning read their weights from." "Filesystem" {
                tags "Filesystem"
            }

            # Prose sections, ordered by filename.
            !docs docs

            # Decision records. The reasoning -- including what was tried
            # and abandoned -- has a longer shelf life than the diagrams.
            !adrs decisions

            library = container "Library Folder" "A plain folder of PDFs and EPUBs on the host, anywhere under the user's home. Auto-imported on a recursive walk -- the books stay the user's files, in their own layout." "Filesystem" {
                tags "Filesystem"
            }
        }

        # -- Relationships: people and external systems -----------------

        reader -> kotoba.desktop "Opens and closes the app"
        reader -> kotoba.spa "Uploads books, reads and listens"
        reader -> koreader "Reads the same books on a Kindle"
        koreader -> kotoba.library "Leaves .sdr position sidecars beside each book" "Filesystem"
        kotoba.kokoroPool -> huggingface "Downloads its pinned weights once" "HTTPS"

        # -- Relationships: container level ------------------------------

        kotoba.spa -> kotoba.api "Reads documents, streams chunk audio, subscribes to progress" "REST + SSE"

        kotoba.desktop -> kotoba.spa "Serves the window's files" "kotoba:// scheme"
        kotoba.desktop -> kotoba.api "Starts and stops it; passes the window's /api requests on" "HTTP over a unix socket (Windows: loopback port)"
        kotoba.desktop -> kotoba.kokoroPool "Starts and stops as many processes as the api asks for" "Child processes"
        kotoba.desktop -> kotoba.voiceModels "Starts the models that are on; stops them" "Child processes"

        kotoba.api -> kotoba.db "Reads and writes document, chunk-audio, job and settings rows" "SQL (aiosqlite)"
        kotoba.api -> kotoba.docstore "Writes extraction output, cached audio and exports" "Filesystem"
        kotoba.api -> kotoba.library "Scans for books, imports them, reads KOReader sidecars, deletes purged sources" "Filesystem"
        kotoba.api -> kotoba.kokoroPool "Loads, unloads and synthesizes chunks -- dispatched per replica" "HTTP/JSON"
        kotoba.api -> kotoba.voiceModels "Loads (downloading the weights), unloads and synthesizes chunks for books set to them" "HTTP/JSON"
        kotoba.voiceModels -> huggingface "Downloads pinned weights when turned on" "HTTPS"
        kotoba.voiceModels -> kotoba.models "Reads model weights" "Filesystem"

        kotoba.kokoroPool -> kotoba.models "Reads model weights" "Filesystem"
        kotoba.api -> kotoba.models "Reads the edition matcher and the translator" "Filesystem"
        kotoba.api -> huggingface "Downloads language learning's models when first needed" "HTTPS"
        kotoba.api -> dictionarySites "Downloads a dictionary when asked to" "HTTPS"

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
        kotoba.spa.apiClient -> kotoba.api.enginesRouter "Reads engine status, previews voices" "JSON/HTTPS"
        kotoba.spa.apiClient -> kotoba.api.settingsRouter "Reads and writes defaults and live switches" "JSON/HTTPS"
        kotoba.spa.apiClient -> kotoba.api.generationRouter "Enqueues and reorders books" "JSON/HTTPS"
        kotoba.spa.apiClient -> kotoba.api.exportsRouter "Starts and polls exports" "JSON/HTTPS"
        kotoba.spa.apiClient -> kotoba.api.libraryRouter "Triggers a folder sync" "JSON/HTTPS"
        kotoba.spa.apiClient -> kotoba.api.learningRouter "Reads translations, looks up and saves words" "JSON/HTTPS"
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

        kotoba.api.enginesRouter -> kotoba.api.engineManager "Reads merged status; loads ahead of time"
        kotoba.api.settingsRouter -> kotoba.api.engineManager "Applies the VRAM reserve immediately"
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
        kotoba.api.engineManager -> kotoba.voiceModels "The same contract" "HTTP/JSON"

        kotoba.api.engineScaler -> kotoba.api.vramReader "Reads free VRAM before growing or shrinking"
        kotoba.api.engineScaler -> kotoba.api.scheduler "Asks which book is being prepared, and how fast"
        kotoba.api.engineScaler -> kotoba.api.dbLayer "Reads the engines-per-book setting"
        kotoba.api.engineScaler -> kotoba.api.eventBus "Publishes the wanted pool size"
        kotoba.api.enginesRouter -> kotoba.api.engineScaler "Tells the desktop app which engines to run, and how many of each"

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
        kotoba.api.learningRouter -> kotoba.api.learningEditions "Sets, corrects and removes a book's reference"
        kotoba.api.learningRouter -> kotoba.api.learningWords "Splits, looks up and saves words"
        kotoba.api.learningRouter -> kotoba.api.engineManager "Has one word or sentence spoken"
        kotoba.api.learningEditions -> kotoba.docstore "Reads both books' text; writes reference.json" "Filesystem"
        kotoba.api.learningEditions -> kotoba.models "Loads the edition matcher or the translator" "Filesystem"
        kotoba.api.learningEditions -> huggingface "Downloads those two models" "HTTPS"
        kotoba.api.learningEditions -> kotoba.api.dbLayer "Keeps its jobs and the corrections made by hand"
        kotoba.api.learningEditions -> kotoba.api.eventBus "Publishes reference.changed"
        kotoba.api.learningWords -> dictionarySites "Downloads dictionaries" "HTTPS"
        kotoba.api.learningWords -> kotoba.docstore "Reads the dictionaries" "Filesystem"
        kotoba.api.learningWords -> kotoba.models "Loads the matcher, to find a word's meaning in its sentence" "Filesystem"
        kotoba.api.learningWords -> kotoba.api.dbLayer "Keeps the words known, being learned and saved"
        kotoba.api.trash -> kotoba.api.dbLayer "Deletes rows past the retention window"
        kotoba.api.trash -> kotoba.docstore "Removes the document directory" "Filesystem"
        kotoba.api.trash -> kotoba.library "Deletes a purged library book's source file" "Filesystem"
        kotoba.api.dbLayer -> kotoba.db "SQL" "aiosqlite"

        # -- Relationships: engine components ----------------------------

        kotoba.api.engineManager -> kotoba.kokoroPool.contractServer "Drives the engine contract" "HTTP/JSON"
        kotoba.kokoroPool.contractServer -> kotoba.kokoroPool.backend "Calls load / prepare / synth / voices"
        kotoba.kokoroPool.contractServer -> kotoba.kokoroPool.guard "Runs every attempt through the bounds check"
        kotoba.kokoroPool.guard -> kotoba.kokoroPool.backend "Retries with a fresh seed on a bad attempt"
        kotoba.kokoroPool.backend -> kotoba.models "Loads weights" "Filesystem"

        # -- Relationships: server push (SSE) ----------------------------
        # SSE is a push channel, so it is modelled as its own relationship
        # rather than reusing the browser's subscribe arrow -- the dynamic
        # views below need the direction data actually flows.

        kotoba.api -> kotoba.spa "Streams extraction progress, chunk readiness and engine status" "SSE"
        kotoba.api.eventBus -> kotoba.api.eventsRouter "Fans out to every matching subscriber queue"
        kotoba.api.eventsRouter -> kotoba.spa "Streams chunk.ready, job progress and engine.status" "SSE"
        kotoba.api.textpipe -> kotoba.docstore "Reads an uploaded source file" "Filesystem"

        # -- Deployment: the desktop app ---------------------------------
        #
        # What users run (ADR 28, 37). Linux and Windows differ in how the
        # processes reach each other and in what they run on; the prose
        # (docs/07-deployment.md) has the table.

        desktopEnv = deploymentEnvironment "Desktop" {
            deploymentNode "The user's computer" "Linux (GPU or CPU) or Windows (CPU). No Docker." "Linux / Windows" {
                deploymentNode "Kotoba window" "Everything below starts and stops with it." "Electron" {
                    containerInstance kotoba.desktop
                    containerInstance kotoba.spa
                }
                deploymentNode "Python runtime" "Built by the bundled uv on first run, from pinned lock files." "Python 3.12, native processes" {
                    containerInstance kotoba.api
                    containerInstance kotoba.kokoroPool
                    containerInstance kotoba.voiceModels
                }
                deploymentNode "User's folders" "~/.local/share/kotoba, or %LOCALAPPDATA%\\Kotoba; and the library folder the user chose." "Filesystem" {
                    containerInstance kotoba.db
                    containerInstance kotoba.docstore
                    containerInstance kotoba.models
                    containerInstance kotoba.library
                }
            }
        }

        # -- Deployment: development -------------------------------------

        development = deploymentEnvironment "Development" {
            devLaptop = deploymentNode "Laptop" "Edits and runs everything: tests (one file at a time while iterating), the stack via `just up`, and the desktop app. No GPU, so engines run on CPU." "Linux, no GPU" {
                tree = infrastructureNode "Working tree" "~/aldea/Kotoba -- edited and run here." "git"
            }
            devServer = deploymentNode "arch-server" "Optional: a test run on the GPU via `just remote <recipe>`, and where releases are built and published: the desktop app packages and the AUR package kotoba-audiobooks-bin (ADR 27). No images since ADR 28." "Arch Linux / ROCm" {
                devCheckout = deploymentNode "Dev checkout" "~/aldea/Kotoba-dev -- the working tree, uncommitted edits included, mirrored here by `just remote <recipe>`." "rsync + just" {
                    devApi = deploymentNode "api (dev)" "The dev checkout's api container." "Container" {
                        containerInstance kotoba.api
                    }
                    devEngine = deploymentNode "engine-kokoro (dev)" "One container is enough for a test run." "Container" {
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

        container kotoba "Containers" "The browser tier, the orchestrator, the engines, and the four filesystem/database stores." {
            include *
            autolayout lr
        }

        component kotoba.api "ApiComponents" "Inside the orchestrator: the HTTP surface, the scheduler and GPU arbitration, ingestion, the audio cache, and the library lifecycle." {
            include *
            autolayout lr
        }

        component kotoba.api "ApiSynthesisPath" "The API narrowed to the synthesis path: what decides that a chunk needs audio, which replica gets the work, and who is told when it lands." {
            include kotoba.api.audioRouter kotoba.api.eventsRouter kotoba.api.scheduler kotoba.api.engineManager kotoba.api.engineScaler kotoba.api.vramReader kotoba.api.generationQueue kotoba.api.eventBus kotoba.api.audioStore kotoba.api.timings kotoba.api.dbLayer kotoba.api.config kotoba.spa kotoba.kokoroPool kotoba.voiceModels kotoba.db kotoba.docstore
            autolayout lr
        }

        component kotoba.api "ApiIngestionPath" "The API narrowed to ingestion: upload or folder import, through extraction, to a readable document." {
            include kotoba.api.documentsRouter kotoba.api.libraryRouter kotoba.api.extraction kotoba.api.textpipe kotoba.api.librarySync kotoba.api.libraryScan kotoba.api.koreaderSidecar kotoba.api.readingProgress kotoba.api.trash kotoba.api.eventBus kotoba.api.dbLayer kotoba.spa kotoba.db kotoba.docstore kotoba.library
            autolayout lr
        }

        component kotoba.api "ApiLearning" "The API narrowed to language learning: a translation beside the book, and its words." {
            include kotoba.api.learningRouter kotoba.api.learningEditions kotoba.api.learningWords kotoba.api.engineManager kotoba.api.eventBus kotoba.api.dbLayer kotoba.spa kotoba.db kotoba.docstore kotoba.models huggingface dictionarySites
            autolayout lr
        }

        component kotoba.spa "ReaderComponents" "Inside the desktop reader. The player classes are framework-free -- PlayerContext is the only file allowed to touch React." {
            include *
            autolayout lr
        }

        component kotoba.kokoroPool "EngineComponents" "Inside an engine process. Everything except the backend is shared by every engine." {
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
            kotoba.api -> kotoba.kokoroPool "POST /synthesize to the engine's first process, which playback comes first on"
            kotoba.kokoroPool -> kotoba.models "Loads weights (cold start only)"
            kotoba.api -> kotoba.docstore "Writes the .opus and its word-timing sidecar"
            kotoba.api -> kotoba.spa "chunk.ready"
            kotoba.spa -> kotoba.api "Fetches the .webm remux and the timings, ~3 chunks ahead"
            autolayout lr
        }

        dynamic kotoba "BackgroundGeneration" "Generating whole books without anyone reading -- the only other way the engines are ever used. One book at a time, every process on it." {
            reader -> kotoba.spa "Queues books with Generate / Generate all"
            kotoba.spa -> kotoba.api "POST /api/generation/queue"
            kotoba.api -> kotoba.db "Assigns each book a queue_position"
            kotoba.api -> kotoba.kokoroPool "Every process of the pool works on the first queued book, each on other chunks"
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

        deployment kotoba "Desktop" "DesktopDeployment" "What users run: one window that starts and stops everything else." {
            include *
            autolayout lr
        }

        deployment kotoba "Development" "DevelopmentDeployment" "The laptop edits and runs; arch-server is opt-in for full GPU test runs and release builds." {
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
