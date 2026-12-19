"""Tesseract over stdin/stdout, in place of pytesseract's temp files.

pytesseract writes the page image to a temp file and passes that path to
the `tesseract` program on its command line. On Windows a console
program's argv goes through the ANSI code page, so for a user whose temp
dir (under their profile) has a character outside it -- "Łukasz", "Пётр",
"山田" -- tesseract can't open the file and every OCR'd page comes back
empty. Here the PNG goes in on stdin and the result comes back on stdout:
no path is ever passed. The output matches pytesseract's `image_to_string`
and `image_to_data(output_type=Output.DICT)` (whose TSV parser is reused).
"""

from __future__ import annotations

import io
import re
import subprocess
import sys

TESSERACT = "tesseract"


def _exec(args: list[str], data: bytes = b"") -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            [TESSERACT, *args],
            input=data,
            capture_output=True,
            # No console window flashing up per page on Windows.
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
    except FileNotFoundError:
        raise RuntimeError("tesseract is not installed") from None


def _run(img, lang: str, *config: str) -> str:
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    proc = _exec(["stdin", "stdout", "-l", lang, *config], buf.getvalue())
    if proc.returncode != 0:
        raise RuntimeError(f"tesseract exited {proc.returncode}: {proc.stderr.decode('utf-8', 'replace').strip()[:300]}")
    # Windows' tesseract writes stdout in text mode (CRLF).
    return proc.stdout.decode("utf-8", "replace").replace("\r\n", "\n")


def languages() -> set[str]:
    """The installed models ("eng", "deu", "osd", ...)."""
    proc = _exec(["--list-langs"])
    if proc.returncode != 0:
        raise RuntimeError(f"tesseract --list-langs exited {proc.returncode}")
    # The first line is a heading (on stderr in some versions).
    out = proc.stdout.decode("utf-8", "replace").splitlines()
    return {line.strip() for line in out if re.fullmatch(r"[\w/-]+", line.strip())}


def script(img) -> str | None:
    """The script Tesseract thinks the page is in ("Latin", "Cyrillic",
    "Japanese", ...), or None when there is too little text or it isn't
    sure. Needs the `osd` data."""
    try:
        out = _run(img, "osd", "--psm", "0")
    except RuntimeError:  # "Too few characters"
        return None
    name = re.search(r"^Script: (\S+)", out, re.M)
    conf = re.search(r"^Script confidence: ([\d.]+)", out, re.M)
    return name.group(1) if name and conf and float(conf.group(1)) >= 1.0 else None


def image_to_string(img, lang: str) -> str:
    return _run(img, lang)


def image_to_data(img, lang: str) -> dict[str, list]:
    from pytesseract.pytesseract import file_to_dict

    return file_to_dict(_run(img, lang, "tsv"), "\t", -1)
