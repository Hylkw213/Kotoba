## Introduction

Kotoba is a fully local EPUB and PDF reader that reads aloud: a PDF or EPUB goes
in, and streamed speech with word-level highlighting comes out, synthesized by TTS models
running on the machine's own GPU or CPU. Whole documents can also be exported as
an M4B or MP3. A book in a language the reader is learning can have a
translation beside it, with its words a click away. No cloud service is contacted at inference time.

### Scope and constraints

These shape almost every decision recorded here:

- **One user, one machine.** No accounts, no multi-tenancy, no per-user
  tables. On Linux the desktop app opens no TCP port for its api and engines
  (ADR 30); on Windows they use loopback ports that need a token made at
  every launch (ADR 37). The compose route binds to `127.0.0.1`. The phone
  app is reached by connecting out to it (ADR 32).
- **One consumer GPU, shared with the desktop.** The same card runs the
  compositor and, quite likely, a game. ROCm gives the app no QoS, no
  preemption and no VRAM partitioning, so arbitration is cooperative and
  its limits are stated rather than hidden (ADR 10).
- **Local-first.** A voice model's weights are downloaded once, when it is
  first used, and so are language learning's models and dictionaries
  (ADR 53). After that, nothing needs a network. The only other request is
  the update check, which is off until the user turns it on (ADR 39).
- **Latency is perceptible.** Audio must start playing before the book has
  been synthesized, so generation is scheduled just ahead of the playhead
  rather than run to completion first.
- **A GPU is optional.** Without one, Kokoro runs on the CPU with ONNX
  Runtime (ADR 41). Development happens on a laptop without a GPU, where
  everything runs (ADR 21, which said otherwise, is superseded).

### How to read this model

The **Containers** view is the one diagram to start with. **Playback** and
**SynthesisLoop** together explain the core mechanism. The decision records
are the part of this documentation with the longest shelf life — they carry
the reasoning, including the approaches that were tried and abandoned.

The phone app (`apps/mobile`) is not in the model yet. ADR 32, 44, 45 and 49 and
`docs/kotoba-connect.md` describe it.
