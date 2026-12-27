# The desktop app installs the same package set natively from
# apps/desktop/runtime/ (scripts/lock-desktop-runtime.sh mirrors the list
# below): keep the two in step.
FROM audiobook-engine-base

# misaki WITHOUT its [en] extra: that extra pulls phonemizer-fork and
# espeakng-loader (both GPL-3.0), which load libespeak-ng into the engine
# process. engine_kokoro/espeak_cli.py runs the `espeak-ng` program (from
# engines/base) as a separate process instead. Of [en]'s other deps, only
# num2words and spacy are needed (then Chinese and Japanese: jieba to
# mojimoji, for engine_kokoro/cjk.py) (spacy-curated-transformers is for
# misaki's trf=True model, which the engine doesn't use). kokoro itself
# declares `misaki[en]`, so it goes in with --no-deps and its remaining
# deps are listed here (torch comes from engines/base), plus attrs: kokoro's
# custom_stft.py does `from attr import attr` without declaring it (misaki[en]
# used to bring attrs in by accident). onnxruntime runs the model on a CPU
# (ADR 41); torch does on a GPU.
RUN pip install --no-cache-dir \
        "misaki==0.9.4" num2words spacy \
        huggingface-hub loguru numpy transformers attrs onnxruntime \
        jieba pypinyin cn2an ordered-set \
        fugashi unidic-lite jaconv mojimoji \
        soundfile fastapi "uvicorn[standard]" python-multipart \
    && pip install --no-cache-dir --no-deps kokoro==0.9.4 \
    && python -c "import importlib.util as u, sys; bad = [m for m in ('phonemizer', 'espeakng_loader') if u.find_spec(m)]; sys.exit(f'GPL in-process espeak present: {bad}' if bad else 0)" \
    && espeak-ng --version

# misaki's English G2P needs spaCy's en_core_web_sm and otherwise
# downloads it on the first /load, into the container's own filesystem:
# once per fresh container (after every rebuild), and a
# silent first-play failure wherever GitHub is unreachable. Baked in
# here, so the download happens once at build time and fails loudly.
# 3.8.0 matches the spacy 3.8.x that misaki pulls in.
RUN pip install --no-cache-dir \
        https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl

COPY LICENSE THIRD_PARTY_NOTICES.md /licenses/
COPY engines/common /app/common
COPY engines/kokoro /app/engine_kokoro

ENV ENGINE_MODULE=engine_kokoro.engine
ENV ENGINE_PORT=8101
ENV PYTHONUNBUFFERED=1

EXPOSE 8101

CMD ["python", "-m", "common.run"]
