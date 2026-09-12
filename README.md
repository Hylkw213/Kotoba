# Local Speechify

A fully local "Speechify": upload a PDF, get clean extracted text split
into segments, synthesized by a locally-running TTS model (your choice of
engine/voice), and played back in the browser with the spoken text
highlighted as it plays — streaming audio as soon as the first segments are
ready. Whole documents can also be exported as an M4B/MP3 audiobook. No
cloud calls at inference time; everything runs in Docker Compose on your
own GPU.

Status: **M0** (compose skeleton, engine contract, Kokoro engine). See
`CLAUDE.md` for repo conventions and the full implementation plan for the
rest of the roadmap.

## Quickstart

```sh
just up      # builds engines/base, then api + engine-kokoro; starts both
```

Then:

```sh
curl localhost:8101/health                       # {"loaded": false, ...}
curl -X POST localhost:8101/load                  # 202, starts loading in the background
curl localhost:8101/health                        # poll until "warm": true
curl -X POST localhost:8101/synthesize \
    -H 'content-type: application/json' \
    -d '{"text":"Hello world, this is Kokoro speaking.","voice":"af_heart"}'
curl localhost:8000/api/engines | python3 -m json.tool
```

Other recipes: `just down`, `just dev` (api with hot reload), `just test`,
`just models` (pre-pull weights), `just smoke` (end-to-end check), `just
contract [url]` (engine HTTP contract test, defaults to Kokoro), `just
logs`.

## First-run notes

- **First `/load`** on `engine-kokoro` downloads Kokoro's weights (~0.3 GB)
  into `./models/hf` and runs a warm-up synthesis so MIOpen's kernel search
  happens then, not on your first real request. On a cold GPU cache this
  can take several minutes; subsequent loads are fast (the `miopen_cache`
  Docker volume persists the kernel search results).
- **GPU**: engines request `/dev/kfd` + `/dev/dri` and your host's `video`/
  `render` group GIDs (baked into `docker-compose.yml`'s `x-rocm` anchor —
  adjust `group_add` there if your host's GIDs differ from `983`/`987`).
  If ROCm isn't usable in-container, set `ENGINE_DEVICE=cpu` in `.env` as a
  fallback (copy `.env.example` first).
- **ROCm wheel choice**: `engines/base/Dockerfile` installs `torch==2.9.1`
  / `torchaudio==2.9.1` from the `rocm6.4` PyTorch wheel index — verified
  available for cp312 and matches the plan's pin exactly (no fallback to a
  different ROCm/torch version was needed).
- Only `engine-kokoro` and `api` are built/verified so far; `engine-
  chatterbox`, `engine-qwen3tts`, and `engine-tada` have Dockerfiles staged
  for later milestones but are not yet buildable end-to-end.
- The web UI (`apps/web`) doesn't exist yet (lands in M2) — `api` serves a
  placeholder page at `http://localhost:8000` in the meantime.

## Layout

See `CLAUDE.md` for conventions and the plan's "Repository layout" section
for the full module map.
