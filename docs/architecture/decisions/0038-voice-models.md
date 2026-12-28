# 38. Voice models: Kokoro plus Kitten TTS, Zonos 3 and VoxCPM2, chosen per book

Date: 2026-12-12

## Status

Accepted. Adds to ADR 1 (engines as HTTP services) and ADR 33 (preparing a
book's audio). Brings back a word aligner, which an earlier engine used and
was removed with it. Reverses the 2026-12-06 "notice only" choice for books
in languages Kokoro can't read, for the languages the new models speak.

## Context

Kokoro is small, fast and good in English, but it speaks 7 languages (not
Dutch or German), and it sounds flat over a whole book. A benchmark on this
project's machines (2026-12) shortlisted three more open models:

| Model | Languages | Download | Speed, GPU / CPU (× real time) | Timings |
|---|---|---|---|---|
| Kokoro | 7 | 330 MB | ~30 / ~5 | native |
| Kitten TTS 2 Mini | 15 | 150 MB (CPU, ONNX) / 395 MB (GPU) | ~18 / ~4 | none |
| Zonos 3 Mini | 20 | 2.4 GB | ~4 / ~1.5 | none |
| VoxCPM2 | 30+ | 5 GB | ~1.2 / unusable | none |

None is best at everything, so users should choose. A book takes from minutes
to a day to prepare depending on the model, so the choice has to be made with
the time in front of you, before preparing starts.

## Decision

- **Four engines, each its own process.** `engines/kitten`, `engines/zonos`
  and `engines/voxcpm` implement the same HTTP contract as Kokoro. The api's
  `engines.yaml` lists all four. Each entry gives the download size and a
  first-guess speed per device, the languages, the license and the pinned
  Hugging Face revision of the weights.
- **Kokoro is always on; the others are off until turned on** in Settings >
  Voices > Voice models, or from the Prepare dialog. (Replaced on
  2026-12-23: there is no on/off any more, see the addition below.) The list
  of models that are on is stored in `settings.enabled_engines_json`
  (schema 39). Turning a model on starts its process (the desktop app polls
  `GET /api/engines/processes`; `apps/desktop/src/engines.js`, ADR 54) and loads
  it, which downloads the weights with progress shown
  (`engines/common/hf_download.py`). A download counts as complete only when
  its marker file is written. "Remove download" deletes the weights.
  Pickers show only engines that are on.
- **VoxCPM2 is GPU only.** On a CPU it takes several times longer than the
  audio it makes, so the catalog drops `gpu_only` engines when the device is
  `cpu`. If the GPU is missing the engine refuses to load anyway. Windows
  (CPU only, ADR 37) keeps Kokoro alone for now.
- **Choose per book, with an estimate.** Library > Prepare opens a dialog
  listing every model that speaks the book's language, each with the time it
  would take on this computer. The estimate is the book's remaining audio
  length (words at 155 a minute, divided by the book's speed) divided by the
  model's speed. The speed is measured: `EngineSpeed` (`engine_speed.json`)
  keeps a running average per engine and device of audio seconds made per
  wall second. It is used once 60 s of audio has been made, and the
  catalog's guess before that. A model that isn't downloaded can be
  downloaded right there. Confirming switches the book's engine and voice.
  Audio already prepared with another voice is redone, and the dialog says
  so first. Prepare queues the book directly only when there is nothing to
  choose: one model with one voice. (At first it did so whenever only Kokoro
  was available; since #315 the dialog opens for Kokoro's voices too.)
- **A word aligner for the three new engines** (`timing_source: "aligned"`,
  a new value in the wire schema). `engines/common/align.py` runs
  faster-whisper `base` (int8, CPU, 148 MB) on each take and lines the
  recognized words up with the text (difflib). Each word then gets real
  start and end times; words it didn't hear are spread out by length. The
  aligner also tells the guard when a take stopped early (the last word heard
  is short of 80% of the text). The guard retries those takes like any other
  failure (`SynthAttempt.complete`). Kokoro keeps its native timings.
  (Since #325 only Zonos 3 and VoxCPM2 need it: Kitten predicts how long each
  sound lasts, as Kokoro does, and `engines/common/spoken_words.py` turns that
  into word times. The aligner now also gives Whisper the text itself to time,
  not only what it heard. That took the typical error from 65 to about 25 ms.)
- **Non-English books.** When a book's language isn't spoken by its engine,
  `auto_pick_voice` moves it to the first engine that is on and has a voice
  in that language (Kokoro first). If only a model that is off speaks it, the
  player bar says which model to turn on.
- **Licenses.** Every model and package is Apache-2.0, MIT or BSD-style,
  except two LGPL libraries that are imported unmodified and can be replaced:
  soxr, and PyAV's FFmpeg libraries. Kitten's GPL phonemizer dependency is
  not installed. Kitten uses Kokoro's `espeak_cli` instead, so espeak-ng
  runs as a separate program (ADR 26). VoxCPM's torchaudio import is
  stubbed: nothing it calls at synthesis time uses it.

## Consequences

- The desktop runtime gains about 20 packages per flavor (faster-whisper,
  CTranslate2, PyAV, librosa, numba, scikit-learn, SciPy, ...), plus the
  three engines' own packages. They are installed on first run whether or
  not a voice model is turned on. The weights, the large part, are
  downloaded only when a model is turned on.
- Up to four engine processes may run at once. ADR 36's scheduler and the
  VRAM governor treat them like any other engine (`expected_vram_mb`).
- An aligned engine spends extra CPU time on every chunk for the aligner,
  which is included in the measured speed. In exchange, a model that skips
  the end of a sentence is caught.
- Compose: the three engines are under the `voice-models` profile, and the
  api offers only Kokoro unless `KOTOBA_ENGINES` lists more. With compose the
  api can't see the GPU, so set `KOTOBA_DEVICE=gpu` to offer VoxCPM2.
- The app ships a short sample of every voice of every model
  (`apps/web/public/voice-samples/<model>/<voice>.opus`, about 8 MB in all)
  and `index.json`, the list of every model's voices. A model that isn't
  running can't list its voices, so without the index the Prepare dialog
  could only offer a model's voices once it was downloaded. When a model
  adds or renames a voice, rerun `scripts/make-voice-samples.py` (it needs
  the models downloaded and, for VoxCPM2, a GPU).

## Addition (2026-12-20): voices of the user's own

VoxCPM2 can make a voice from a description, but every take is another
speaker, also with the same words. So the description is only used to make
takes (`POST /voices/designs/takes`); the one the user saves
(`POST /voices/designs`) becomes a reference clip, like the built-in
narrators, and every chunk is read with that. Clips are in
`<models>/voxcpm-voices` (`engines/common/own_voices.py`), apart from the
weights, so removing the model's download keeps them.

What each model can do decides what is offered, per language, in `/info`:

- **Cloning** (`POST /voices/clones`; VoxCPM2, Zonos 3) stores the recording as
  such a clip. The api cuts it to 20 seconds of mono sound with ffmpeg first.
- **Pace** (`POST /voices/paces`; Zonos 3) is a voice of its own rather than a
  setting, because prepared audio is kept per voice. The model takes UTF-8 bytes
  per second, which isn't comparable across scripts, so Latin script only.
- **Blends** (Kokoro, Kitten TTS) share `engines/common/blends.py`.

The description feature also means that VoxCPM2 takes bracketed text for an instruction
and leaves it out, in the middle of a sentence too. Its engine turns brackets
into pauses before synthesis (`speakable`).

## Addition (2026-12-23): no on/off, engines run while needed (#340)

A switch per model asked the user to manage something they can't judge:
whether a separate process should hold a model in memory. Now a model is
either not downloaded ("Download · size") or downloaded, and then it can be
used; a downloaded model's row has only a trash button. Migration 48 drops
`settings.enabled_engines_json`.

- **The api decides which engines run** (`services/voice_models.py`).
  `GET /api/engines/processes` lists Kokoro, plus each voice model that is
  downloading, that something is waiting for, or that loaded or made audio
  in the last `IDLE_STOP_S` (10 minutes; `KOTOBA_ENGINE_IDLE_S` overrides
  it). The desktop app and the worktree hub follow that list, so an engine
  stops 10 minutes after its last use and starts again when it is needed.
- **Whatever needs a model waits for it.** Every load goes through
  `EngineManager._acquire_instance`, which first calls
  `VoiceModels.need`: that keeps the model wanted and, when its engine is
  stopped, asks for it and waits (up to `START_TIMEOUT_S`, longer while the
  CPU packages install) until it answers. Meanwhile the model reads
  "starting". So preparing a book, a sample (Listen) or live reading on a
  stopped model works the same as on a running one, only slower to begin.
- **A stopped engine isn't broken.** The api marks it `parked`: its status
  reads "idle" (not "unreachable", which would raise the engine-down banner
  and the scheduler's recovery logic), with the voices and languages it
  reported when it last ran. Those are kept in `engine_voices.json` in the
  data folder, so pickers still list a model's own voices after a restart
  (the shipped sample index covers the built-in ones regardless).
- **Downloaded counts as available.** A new book moves to a downloaded
  model that speaks its language (`doc_language.choose_voice`); pickers
  offer the downloaded models. `GET /api/models` keeps `enabled` (now
  "downloaded or downloading") for older clients and adds `running` and
  `loaded`. `PUT /api/models/{id}` with `enabled: true` downloads, `false`
  cancels a download.
- **Models are managed where a voice is chosen.** Settings has no "Voice
  models" section any more: the model list of the shared voice menu
  (`VoiceChooser`: the Prepare dialog and Settings' voice per language)
  gives each model its own small action after Listen: download (with its
  size; progress and cancel in the row), or a trash button for a
  downloaded one (asks first). Kokoro has none. A model this computer
  can't run is listed dimmed, with the reason, and can't be chosen.
- **Removing a download is refused while the model is in use** (409): its
  engine is starting, making audio, or did so in the last 15 seconds. A book
  being prepared with it would otherwise fail part-way and fetch the model
  again at once. The dialog shows the api's answer.
