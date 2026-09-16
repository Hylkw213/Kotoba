# Chatterbox shipped voices (M5)

Chatterbox needs a 5-10s reference clip per voice (zero-shot cloning); these
four ship inside the image at `engines/chatterbox/voices/*.wav`. Metadata for
`GET /voices` is in `voices.json` alongside them.

## Provenance

Real human, CC0/public-domain recordings (LibriVox) were the preferred
source per the plan, but `librivox.org` was unreachable from the sandbox
this milestone was built in (`archive.org` itself was reachable, so a
LibriVox recording's audio could plausibly have been fetched from its
`archive.org` mirror, but the catalog page needed to attribute the specific
reader by name never loaded — attribution matters more than convenience
here, so that path was abandoned rather than shipping an unattributed
clip). Falling back to the plan's documented alternative:

**All four clips are synthetic**, generated locally with **Kokoro-82M**
(Apache-2.0, `engines/kokoro`) via `POST :8101/synthesize`, one clip per
Kokoro preset voice, each reading a distinct made-up sentence (no copyrighted
text). Since Kokoro's own voice packs are themselves synthetic style
embeddings (not recordings of a real identifiable person), these clips carry
no personal-data or copyright concerns and are safe to ship and clone from.

| File | Source Kokoro voice | Sentence read | Duration |
|---|---|---|---|
| `bella.wav` | `af_bella` (US female) | "The old lighthouse stood on the edge of the cliff, its beam sweeping slowly across the dark water every night, guiding tired sailors safely home to harbor." | 9.17 s |
| `michael.wav` | `am_michael` (US male) | "Somewhere beyond the last ridge of hills, the river widened and grew calm, and travelers who followed it always found a quiet village waiting at its end." | 9.67 s |
| `emma.wav` | `bf_emma` (British female) | "It was a bright, cold morning in early spring when the garden gate finally opened, and the children ran out to see whether the first flowers had bloomed." | 7.83 s |
| `george.wav` | `bm_george` (British male) | "The engineer studied the old blueprint for a long while before deciding that the bridge could be rebuilt using half the steel the original plans had called for." | 9.98 s |

All four: mono, 24 kHz, 16-bit PCM WAV (Kokoro's native output format,
already what `common/voices.py` normalizes uploads to and what Chatterbox's
`S3GEN_SR` expects). Generated 2026-09-12 via:

```
curl -s -X POST http://localhost:8101/synthesize \
  -H "Content-Type: application/json" \
  -d '{"text": "<sentence>", "voice": "<kokoro_voice_id>"}' \
| python3 -c "import json,base64,sys; d=json.load(sys.stdin); open('out.wav','wb').write(base64.b64decode(d['audio_wav_b64']))"
```

**To swap in real CC0/public-domain human recordings later**: LibriVox
recordings are public domain in the US and archive.org mirrors LibriVox
audio directly (e.g. `https://archive.org/download/<identifier>/<file>.mp3`,
discoverable via `https://archive.org/advancedsearch.php?q=collection:librivoxaudio...`),
so once `librivox.org` (needed only to attribute the specific reader by
name) is reachable, trim a clean 5-10s excerpt with `ffmpeg -i in.mp3 -ss
<start> -t 8 -ac 1 -ar 24000 out.wav` and replace both the `.wav` file and
its `VOICES.md`/`voices.json` entry with the real provenance (archive.org
item URL, LibriVox catalog page, reader name).
