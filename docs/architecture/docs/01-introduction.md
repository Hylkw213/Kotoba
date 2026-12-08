## Introduction

Kotoba is a fully local EPUB and PDF reader that reads aloud: a PDF or EPUB goes
in, and streamed speech with word-level highlighting comes out, synthesized by TTS models
running on the machine's own GPU. Whole documents can also be exported as
an M4B or MP3. No cloud service is contacted at inference time.

### Scope and constraints

These shape almost every decision recorded here:

- **One user, one machine.** No authentication, no multi-tenancy, no
  per-user tables. Every port binds to `127.0.0.1`; remote access is the
  tailnet's job, not the app's.
- **One consumer GPU, shared with the desktop.** The same card runs the
  compositor and, quite likely, a game. ROCm gives the app no QoS, no
  preemption and no VRAM partitioning, so arbitration is cooperative and
  its limits are stated rather than hidden (ADR 10).
- **Local-first.** Model weights are prefetched once and `HF_HUB_OFFLINE=1`
  after that, so nothing leaves the machine at inference time.
- **Latency is perceptible.** Audio must start playing before the book has
  been synthesized, so generation is scheduled just ahead of the playhead
  rather than run to completion first.
- **Development happens on a machine that cannot run it.** The laptop has
  no GPU; everything that executes runs on the server, enforced by tooling
  (ADR 21).

### How to read this model

The **Containers** view is the one diagram to start with. **Playback** and
**SynthesisLoop** together explain the core mechanism. The decision records
are the part of this documentation with the longest shelf life — they carry
the reasoning, including the approaches that were tried and abandoned.
