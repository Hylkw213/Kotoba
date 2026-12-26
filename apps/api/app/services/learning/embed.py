"""Sentence embeddings for matching two editions of a book.

A multilingual model puts a sentence and its translation close together, in
any pair of its languages. It runs on ONNX Runtime with the `tokenizers`
library, both of which the sentence splitter already brings in, so nothing
here needs PyTorch.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import numpy as np

# Longer sentences are cut: the start is plenty to recognise one by.
MAX_TOKENS = 128
# Tokens per model call, padding included. Sentences go in sorted by length,
# so a call holds many short ones or a few long ones.
BATCH_TOKENS = 4096


class Embedder:
    def __init__(self, folder: Path, *, pooling: str, prefix: str = "", threads: int | None = None) -> None:
        import onnxruntime as ort
        from tokenizers import Tokenizer

        options = ort.SessionOptions()
        options.intra_op_num_threads = threads or max(1, (os.cpu_count() or 2) // 2)
        self._session = ort.InferenceSession(
            str(folder / "onnx" / "model_quantized.onnx"), options, providers=["CPUExecutionProvider"]
        )
        self._inputs = {i.name for i in self._session.get_inputs()}
        self._tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self._tokenizer.enable_truncation(MAX_TOKENS)
        self._tokenizer.no_padding()
        self._pooling = pooling
        self._prefix = prefix

    def embed(self, texts: list[str], progress: Callable[[int, int], None] | None = None) -> np.ndarray:
        """One unit-length row per text."""
        encodings = self._tokenizer.encode_batch([self._prefix + t for t in texts])
        order = sorted(range(len(texts)), key=lambda i: len(encodings[i].ids))
        rows: list[np.ndarray | None] = [None] * len(texts)
        done = 0
        at = 0
        while at < len(order):
            end = at + 1
            while end < len(order) and len(encodings[order[end]].ids) * (end + 1 - at) <= BATCH_TOKENS:
                end += 1
            batch = order[at:end]
            width = len(encodings[batch[-1]].ids)
            ids = np.zeros((len(batch), width), dtype=np.int64)
            mask = np.zeros_like(ids)
            for row, i in enumerate(batch):
                n = len(encodings[i].ids)
                ids[row, :n] = encodings[i].ids
                mask[row, :n] = 1
            feed = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in self._inputs:
                feed["token_type_ids"] = np.zeros_like(ids)
            hidden = np.asarray(self._session.run(None, feed)[0], dtype=np.float32)
            if self._pooling == "cls":
                pooled = hidden[:, 0]
            else:
                m = mask[:, :, None].astype(np.float32)
                pooled = (hidden * m).sum(1) / np.maximum(m.sum(1), 1)
            pooled /= np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-9)
            for row, i in enumerate(batch):
                rows[i] = pooled[row]
            done += len(batch)
            at = end
            if progress is not None:
                progress(done, len(texts))
        return np.stack([r for r in rows if r is not None]) if rows else np.zeros((0, 1), dtype=np.float32)
