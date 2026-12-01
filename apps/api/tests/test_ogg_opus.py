"""`ogg_opus.pad`: silence appended to an Ogg/Opus stream without
re-encoding (the `.opus` route's trailing pause)."""

from __future__ import annotations

import array
import json
import shutil
import struct
import subprocess
import tempfile

import pytest

from app.services import audio_store, ogg_opus

ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not on PATH")


def _encode(source_args: list[str], seconds: float) -> bytes:
    """Ogg/Opus exactly like `encode_wav_to_opus` makes it."""
    return subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", *source_args, "-t", str(seconds),
         "-c:a", "libopus", "-b:a", "48k", "-ac", "1", "-ar", "24000", "-f", "ogg", "pipe:1"],
        capture_output=True, check=True,
    ).stdout


def _tone(seconds: float = 1.3) -> bytes:
    return _encode(["sine=frequency=440:sample_rate=24000"], seconds)


def _silence() -> list[bytes]:
    return ogg_opus.silence_packets_from(_encode(["anullsrc=r=24000:cl=mono"], 3))


def _pcm(data: bytes) -> array.array:
    out = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-f", "s16le", "-ac", "1", "-ar", "24000", "-"],
        input=data, capture_output=True, check=True,
    ).stdout
    a = array.array("h")
    a.frombytes(out)
    return a


def _duration(data: bytes) -> float:
    """ffprobe's duration (it needs a seekable file to read an Ogg's end)."""
    with tempfile.NamedTemporaryFile(suffix=".opus") as f:
        f.write(data)
        f.flush()
        out = subprocess.run(
            ["ffprobe", "-v", "quiet", "-print_format", "json", "-show_format", f.name],
            capture_output=True, check=True,
        ).stdout
    return float(json.loads(out)["format"]["duration"])


def test_packet_samples_reads_the_toc():
    assert ogg_opus.packet_samples(bytes([(31 << 3) | 0])) == 960  # CELT FB 20 ms, 1 frame
    assert ogg_opus.packet_samples(bytes([(1 << 3) | 1])) == 1920  # SILK NB 20 ms, 2 frames
    assert ogg_opus.packet_samples(bytes([(3 << 3) | 3, 3])) == 3 * 2880  # SILK 60 ms, code 3 x3
    assert ogg_opus.packet_samples(bytes([(16 << 3) | 0])) == 120  # CELT 2.5 ms
    with pytest.raises(ValueError):
        ogg_opus.packet_samples(b"")


@pytest.mark.parametrize("bad", [b"", b"not ogg at all", b"OggS" + b"\x00" * 10])
def test_pad_rejects_what_it_does_not_understand(bad):
    with pytest.raises(ValueError):
        ogg_opus.pad(bad, 350, [b"\xf8\xff\xfe"])


@ffmpeg
@pytest.mark.parametrize("pad_ms", [60, 350, 1350, 4000])
def test_pad_appends_exact_silence_and_keeps_the_audio(pad_ms):
    src = _tone()
    out = ogg_opus.pad(src, pad_ms, _silence())

    # The original pages are kept byte for byte, apart from the last one.
    first_pages = ogg_opus._pages(src)
    assert out.startswith(b"".join(raw for _, raw in first_pages[:-1]))
    # Every page's CRC is valid, and only the new last page ends the stream.
    pages = ogg_opus._pages(out)
    for page, raw in pages:
        assert struct.unpack_from("<I", raw, 22)[0] == ogg_opus._ogg_crc(raw[:22] + b"\0\0\0\0" + raw[26:])
    assert [bool(p.flags & 0x04) for p, _ in pages] == [False] * (len(pages) - 1) + [True]
    # Exactly `pad_ms` longer, by the granule.
    assert pages[-1][0].granule == first_pages[-1][0].granule + pad_ms * 48
    assert _duration(out) == pytest.approx(_duration(src) + pad_ms / 1000, abs=0.005)

    before, after = _pcm(src), _pcm(out)
    # The speech is not re-encoded: bit-identical, except its last ~0.5 ms,
    # which now overlaps into the following silence frame instead of being
    # the end of the stream (well under 1% of the tone's level).
    edge = len(before) - 12
    assert after[:edge] == before[:edge]
    peak = max(map(abs, before))
    assert max(abs(a - b) for a, b in zip(after[edge:len(before)], before[edge:])) <= peak * 0.01
    tail = after[len(before):]
    # The granule (above) ends the stream exactly; ffmpeg's decoder applies
    # end trimming only to the last page, so it also plays the few ms the
    # encoder had trimmed off the original. Never shorter than the pause.
    assert pad_ms * 24 <= len(tail) <= (pad_ms + 25) * 24
    # That trimmed tail rings out (no click: far below the audio's level),
    # then it is digital silence.
    assert max(map(abs, tail[:480])) <= peak * 0.05
    assert max(map(abs, tail[480:]), default=0) <= 2


@ffmpeg
def test_pad_zero_returns_the_input():
    src = _tone(0.5)
    assert ogg_opus.pad(src, 0, _silence()) == src


@ffmpeg
async def test_ensure_padded_falls_back_to_ffmpeg_when_the_fast_path_fails(tmp_path, monkeypatch):
    """A stream `ogg_opus` can't handle still gets its pause, re-encoded."""
    monkeypatch.setattr(audio_store, "get_docs_dir", lambda: tmp_path)
    opath = audio_store.opus_path("doc-x", "kokoro", "af_heart", 1.0, "chunk-00000")
    opath.parent.mkdir(parents=True)
    src = _tone(0.5)
    opath.write_bytes(src)

    def unsupported(*_a, **_kw):
        raise ValueError("unexpected stream")

    reencodes = []
    real = audio_store.pad_opus_to_file

    async def counting(*a, **kw):
        reencodes.append(a)
        await real(*a, **kw)

    monkeypatch.setattr(ogg_opus, "pad", unsupported)
    monkeypatch.setattr(audio_store, "pad_opus_to_file", counting)
    path = await audio_store.ensure_padded("doc-x", "kokoro", "af_heart", 1.0, "chunk-00000", "opus", 350)
    assert len(reencodes) == 1
    assert _duration(path.read_bytes()) == pytest.approx(_duration(src) + 0.35, abs=0.03)
