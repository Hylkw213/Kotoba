# Troubleshooting

## Desktop app

- **Missing host programs**: Kotoba needs ffmpeg, espeak-ng and tesseract
  (with English data). The app checks at startup and shows the install
  command for your distro; see the README's install section.
- **GPU not used / "no access to the GPU"**: your user must be in the
  `render` and `video` groups (`sudo usermod -aG render,video $USER`, then
  log out and back in), or choose to run on the CPU. Force a mode with
  `KOTOBA_FLAVOR=cpu`, `KOTOBA_FLAVOR=rocm` or `KOTOBA_FLAVOR=cuda`.
- **AMD GPU: `miopenStatusUnknownError`, no voice loads**: the C++ compiler's
  headers are missing (GPU kernels are compiled against them while Kotoba
  runs). Install `g++` (Debian, Ubuntu), `gcc` (Arch) or `gcc-c++ libatomic`
  (Fedora). On these the app checks at startup and shows the command.
- **NVIDIA GPU problems**: NVIDIA support is untested on real hardware.
  Run with `KOTOBA_FLAVOR=cpu` to get going, and please open an issue with
  your card, driver version (`nvidia-smi`) and the logs.
- **First launch is slow**: it downloads the Python runtime (about 0.6 GB).
  What a graphics card needs is offered at the next start. See [configuration](configuration.md).

## Source/Docker stack

- **Anything install-related**: run `just doctor` first; it names the
  problem and the fix.
- **`docker: permission denied`** despite being in the `docker` group:
  group membership is read at login/shell-start, so a `usermod -aG docker`
  doesn't affect shells opened before it. Either log out and back in, or run
  `newgrp docker` (drops you into a subshell with the new group active)
  before any `docker`/`just` commands.
- **GPU not detected / `torch.cuda.is_available()` is `False` in a
  container**: check that `/dev/kfd` and `/dev/dri` exist. Then check that
  `VIDEO_GID`/`RENDER_GID` in `.env` match `getent group video render`;
  they're rewritten on every `just up`, and `compose.gpu.yml`'s `group_add`
  reads them. As a fallback, set `ENGINE_DEVICE=cpu` in `.env`.
- **First GPU synth is very slow (tens of seconds to minutes)**: MIOpen
  JIT-compiles and searches for the fastest GPU kernels the first time it
  sees a given op/shape. `MIOPEN_FIND_MODE=FAST` (already set by
  `compose.gpu.yml`'s GPU overlay) plus the persisted `miopen_cache` Docker
  volume mean this only really costs you once: subsequent `/load`s reuse the
  cached search results and warm up in well under a minute. `POST /load`
  always runs a warm-up synthesis for exactly this reason (so the cost lands
  there, not on a user's first real chunk).
- **`miopenStatusUnknownError` on gfx1100**: seen (and fixed) during
  development. MIOpen JIT-compiles a dropout kernel for any `nn.LSTM` with
  `dropout>0`, and that kernel `#include`s rocrand headers the PyTorch ROCm
  wheel doesn't ship. The fix (zeroing any nonzero `LSTM.dropout` after
  `.eval()`, a no-op in eval mode) is already applied everywhere an
  `nn.LSTM` shows up (`engines/kokoro`); if a *new* engine hits this, apply
  the same fix there.
- **`OfflineModeIsEnabled` / a 401 talking to Hugging Face when you thought
  everything was cached**: double-check `HF_HUB_OFFLINE=1` is actually set
  in `.env` and the container was recreated (`docker compose up -d
  <service>`) after setting it.
- **Deleting `data/` fails with permission errors**: containers write it as
  root; use `sudo`, or see `just prune` in [development](development.md#tests).

## Tests

- A green test run with many skips: ffmpeg-dependent api tests skip when
  ffmpeg is missing.
- Browser E2E timeouts on a CPU-only host: set `E2E_TIMEOUT_SCALE=8`.
- `uv sync` leaves `textpipe` with no importable module: delete
  `apps/api/uv.lock` and `apps/api/.venv` and re-run `uv sync`.

If something isn't covered here, please open an issue.
