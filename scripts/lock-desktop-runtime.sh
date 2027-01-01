#!/usr/bin/env bash
# Regenerates the pinned, hashed Python requirement files the desktop app
# installs into its native runtime on first run (ADR 0028,
# apps/desktop/src/runtime.js):
#
#   apps/desktop/runtime/requirements-cpu.txt   the api and Kokoro on ONNX
#                                               Runtime: no torch (ADR 43)
#   apps/desktop/runtime/requirements-reader.txt  the api alone, enough to open
#                                               books: installed first, the rest
#                                               behind the open window (ADR 58)
#   apps/desktop/runtime/requirements-cpu-models.txt  what the other voice
#                                               models need on top of it,
#                                               installed when one is turned on
#   apps/desktop/runtime/requirements-rocm.txt  torch from the rocm7.2 index
#   apps/desktop/runtime/requirements-cuda.txt  torch from the cu130 index
#                                               (NVIDIA; untested on hardware)
#   apps/desktop/runtime/requirements-cpu-windows.txt  the Windows app's
#                                               (ADR 0037): only Kokoro there
#   apps/desktop/runtime/requirements-nodeps.txt  kokoro, kittenml, voxcpm,
#                                               installed --no-deps (GPU flavors)
#
# The GPU flavors resolve the same inputs (requirements.in, written here from
# packages/textpipe/pyproject.toml, apps/api/pyproject.toml and the lists
# below); only the torch wheel index differs. For the CPU those inputs are
# resolved too, and then split: base.in (no torch) held to the same versions,
# and the rest. So the two parts always fit together.
#
#   ./scripts/lock-desktop-runtime.sh            # update the files for changed inputs
#   ./scripts/lock-desktop-runtime.sh --check    # exit 1 if they're stale
#   ./scripts/lock-desktop-runtime.sh --upgrade  # move every pin to the newest
#
# The current files are the starting point: uv keeps every existing pin
# that still satisfies the inputs, so a new upstream release doesn't make
# the files "stale". Only changed inputs (a dependency added, removed or
# re-constrained) do. --check re-resolves into a temp dir and diffs, so it
# needs network. CI and scripts/release-app.sh run it.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="$REPO_ROOT/apps/desktop/runtime"

CHECK=0
UPGRADE=0
case "${1:-}" in
    -h|--help) sed -n '2,29p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    --check) CHECK=1 ;;
    --upgrade) UPGRADE=1 ;;
    "") ;;
    *) echo "FAIL: unknown argument $1 (--help for usage)" >&2; exit 1 ;;
esac

# What Kokoro needs on ONNX Runtime, without torch or the kokoro package
# (engines/kokoro/onnx_model.py): the CPU's base, with the api and textpipe.
KOKORO_ONNX_DEPS='misaki==0.9.4
jieba
pypinyin
cn2an
ordered-set
fugashi
unidic-lite
jaconv
mojimoji
num2words
spacy
huggingface-hub
numpy
onnxruntime
soundfile
en_core_web_sm @ https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl'

# Kokoro's runtime deps, mirroring engines/kokoro/Dockerfile: misaki WITHOUT
# its [en] extra (GPL phonemizer-fork / espeakng-loader), plus the [en]
# deps that are actually used, kokoro's own deps minus misaki[en], attrs
# (kokoro imports it without declaring it), what misaki's Chinese (jieba to
# ordered-set) and Japanese (fugashi to mojimoji) need, and spaCy's English model.
# kokoro itself goes in requirements-nodeps.txt. Keep this in step with the
# Dockerfile. torch 2.14.1 is the newest on all of the cpu, rocm7.2 and
# cu130 indexes (2.9.1 had published advisories). No torchaudio: nothing
# imports it (not Kotoba, kokoro or misaki), and it stops at 2.11.
KOKORO_DEPS='torch==2.14.1
misaki==0.9.4
jieba
pypinyin
cn2an
ordered-set
fugashi
unidic-lite
jaconv
mojimoji
num2words
spacy
huggingface-hub
loguru
numpy
transformers
attrs
soundfile
en_core_web_sm @ https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl'

# The other engines (ADR 0038). Their own packages go in
# requirements-nodeps.txt (installed --no-deps): their declared deps pull in
# training stacks, web UIs and, for kittenml, the GPL phonemizer, none of
# which they need to synthesize. Listed here is what their synthesis code
# actually imports, on top of Kokoro's list above:
# - kitten (kittenml): onnxruntime, scipy, safetensors (misaki, num2words,
#   transformers, soundfile as for Kokoro). espeak-ng runs as a program,
#   like Kokoro's (engines/kitten/engine.py).
# - zonos (trust_remote_code model): zyphra-textnorm (torch, transformers,
#   safetensors).
# - voxcpm: einops, librosa, regex, tqdm, pydantic. Not torchaudio (stubbed,
#   see engines/voxcpm/engine.py) nor wetext/inflect (only its optional
#   English/Chinese normalizer uses them, which Kotoba doesn't call).
# - the word aligner (engines/common/align.py): faster-whisper.
EXTRA_ENGINE_DEPS='onnxruntime
scipy
safetensors
zyphra-textnorm==0.3.2
einops
librosa
regex
tqdm
pydantic
faster-whisper==1.2.1'

# What the api and textpipe only import when it is needed: the sentence model
# and the language tools. Reading does without until they are there
# (apps/api/app/services/later_packages.py).
NOT_FOR_READING='wtpsplit-lite
faster-whisper
ctranslate2
sentencepiece
simplemma
jieba
pypinyin
fugashi
unidic-lite
numpy
onnxruntime
tokenizers
huggingface-hub
genanki'

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

python3 - "$REPO_ROOT" > "$work/requirements.in" <<'EOF'
import sys, tomllib
root = sys.argv[1]
def deps(path):
    with open(f"{root}/{path}", "rb") as f:
        return tomllib.load(f)["project"]["dependencies"]
print("# textpipe (packages/textpipe/pyproject.toml)")
print("\n".join(deps("packages/textpipe/pyproject.toml")))
print("# api (apps/api/pyproject.toml); textpipe itself is installed from source")
print("\n".join(d for d in deps("apps/api/pyproject.toml") if d != "textpipe"))
EOF
grep -vE "^($(echo "$NOT_FOR_READING" | paste -sd'|'))([^a-z0-9-]|\$)" "$work/requirements.in" > "$work/reader.in"
{ cat "$work/requirements.in"; echo "# kokoro engine on ONNX Runtime"; echo "$KOKORO_ONNX_DEPS"; } > "$work/base.in"
{ echo "# kokoro engine (engines/kokoro/Dockerfile)"; echo "$KOKORO_DEPS"; } >> "$work/requirements.in"
{ echo "# kitten, zonos, voxcpm engines and the aligner"; echo "$EXTRA_ENGINE_DEPS"; } >> "$work/requirements.in"
printf '%s\n' "kokoro==0.9.4" "kittenml==0.9.9" "voxcpm==2.0.3" > "$work/nodeps.in"

compile() {  # compile IN OUT TORCH_BACKEND [PLATFORM] [CONSTRAINTS]
    # Runs inside $work with relative names, so uv's "# via -r requirements.in"
    # annotations don't embed the temp path; --no-header drops the header that
    # would also carry it. That keeps the output stable for --check's diff.
    # Seed the output with the committed file: uv keeps its pins as
    # preferences (unless --upgrade).
    [ "$UPGRADE" -eq 1 ] || cp "$OUT_DIR/$2" "$work/$2" 2>/dev/null || true
    (cd "$work" && uv pip compile "$1" -o "$2" --quiet --python-version 3.12 \
        --python-platform "${4:-x86_64-manylinux_2_28}" --generate-hashes \
        --torch-backend "$3" --no-header ${5:+-c "$5"})
}

echo "==> resolving kokoro, kittenml, voxcpm (no deps)"
[ "$UPGRADE" -eq 1 ] || cp "$OUT_DIR/requirements-nodeps.txt" "$work/" 2>/dev/null || true
(cd "$work" && uv pip compile nodeps.in -o requirements-nodeps.txt --quiet --python-version 3.12 \
    --python-platform x86_64-manylinux_2_28 --generate-hashes --no-deps --no-header)

echo "==> resolving cpu"
# Everything first, starting from the pins in both committed parts...
[ "$UPGRADE" -eq 1 ] || cat "$OUT_DIR/requirements-cpu.txt" "$OUT_DIR/requirements-cpu-models.txt" 2>/dev/null \
    | grep -v '^kittenml==' | python3 "$REPO_ROOT/scripts/split-lock.py" --pins > "$work/cpu-all.txt" || true
compile requirements.in cpu-all.txt cpu
# ... then the base at those versions, and what is left.
python3 "$REPO_ROOT/scripts/split-lock.py" --pins < "$work/cpu-all.txt" > "$work/cpu-pins.txt"
compile base.in requirements-cpu.txt cpu "" cpu-pins.txt
echo "==> resolving reader"
compile reader.in requirements-reader.txt cpu "" cpu-pins.txt
python3 "$REPO_ROOT/scripts/split-lock.py" "$work/cpu-all.txt" "$work/requirements-cpu.txt" "$work/requirements-nodeps.txt" \
    > "$work/requirements-cpu-models.txt"
echo "==> resolving rocm7.2"
compile requirements.in requirements-rocm.txt rocm7.2
echo "==> resolving cu130"
compile requirements.in requirements-cuda.txt cu130
echo "==> resolving cpu (windows)"
compile base.in requirements-cpu-windows.txt cpu x86_64-pc-windows-msvc

FILES=(requirements-reader.txt requirements-cpu.txt requirements-cpu-models.txt requirements-rocm.txt requirements-cuda.txt requirements-cpu-windows.txt requirements-nodeps.txt)
if [ "$CHECK" -eq 1 ]; then
    stale=0
    for f in "${FILES[@]}"; do
        if ! diff -q "$work/$f" "$OUT_DIR/$f" >/dev/null 2>&1; then
            echo "STALE: apps/desktop/runtime/$f" >&2
            stale=1
        fi
    done
    [ "$stale" -eq 0 ] && echo "==> up to date" || { echo "FAIL: run ./scripts/lock-desktop-runtime.sh and commit" >&2; exit 1; }
    exit 0
fi

mkdir -p "$OUT_DIR"
for f in "${FILES[@]}"; do
    cp "$work/$f" "$OUT_DIR/$f"
done
echo "==> wrote ${FILES[*]} to apps/desktop/runtime/"
