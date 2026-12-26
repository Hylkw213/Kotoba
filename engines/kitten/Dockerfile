# Kitten TTS 2 (ADR 0038). The desktop app installs the same packages from
# apps/desktop/runtime/ (scripts/lock-desktop-runtime.sh): keep in step.
FROM audiobook-engine-base

# kittenml --no-deps: its declared deps include phonemizer (GPL-3.0), which
# would load libespeak-ng in-process; engine_kitten runs the espeak-ng
# program through engine_kokoro/espeak_cli.py instead (ADR 0026).
# faster-whisper is the word aligner (engines/common/align.py): only for audio
# made before Kitten had word times of its own.
RUN pip install --no-cache-dir \
        "misaki==0.9.4" num2words huggingface-hub numpy transformers \
        onnxruntime scipy safetensors soundfile "faster-whisper==1.2.1" \
        fastapi "uvicorn[standard]" python-multipart \
    && pip install --no-cache-dir --no-deps kittenml==0.9.9 \
    && python -c "import importlib.util as u, sys; bad = [m for m in ('phonemizer', 'espeakng_loader') if u.find_spec(m)]; sys.exit(f'GPL in-process espeak present: {bad}' if bad else 0)" \
    && espeak-ng --version

COPY engines/common /app/common
COPY engines/kokoro /app/engine_kokoro
COPY engines/kitten /app/engine_kitten

ENV ENGINE_MODULE=engine_kitten.engine
ENV ENGINE_PORT=8102
ENV PYTHONUNBUFFERED=1
EXPOSE 8102
CMD ["python", "-m", "common.run"]
