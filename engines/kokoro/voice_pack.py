"""Reads a Kokoro voice pack (`af_heart.pt`) into a numpy array, without
PyTorch.

`torch.save` writes a zip: `<name>/data.pkl`, a pickle describing the tensor,
and `<name>/data/<key>`, its raw numbers. Unpickling can run code, so (like
`torch.load(weights_only=True)`) only the names a plain float tensor needs
are allowed; anything else is an error.
"""

from __future__ import annotations

import collections
import pickle
import zipfile
from pathlib import Path

import numpy as np

_FLOAT_STORAGE = "FloatStorage"


def _rebuild_tensor(storage: np.ndarray, offset, size, stride, *_ignored) -> np.ndarray:
    """`torch._utils._rebuild_tensor_v2`, for a contiguous tensor."""
    expected, n = [], 1
    for dim in reversed(size):
        expected.insert(0, n)
        n *= dim
    if any(d != 1 and s != e for d, s, e in zip(size, stride, expected)):
        raise pickle.UnpicklingError("voice pack isn't a contiguous tensor")
    if offset < 0 or offset + n > storage.size:
        raise pickle.UnpicklingError("voice pack is smaller than its shape says")
    return storage[offset : offset + n].reshape(size).copy()


class _Unpickler(pickle.Unpickler):
    _ALLOWED = {
        ("torch._utils", "_rebuild_tensor_v2"): _rebuild_tensor,
        ("torch", "FloatStorage"): _FLOAT_STORAGE,
        ("collections", "OrderedDict"): collections.OrderedDict,
    }

    def __init__(self, file, read_storage) -> None:
        super().__init__(file)
        self._read_storage = read_storage

    def find_class(self, module: str, name: str):
        try:
            return self._ALLOWED[(module, name)]
        except KeyError:
            raise pickle.UnpicklingError(f"{module}.{name} isn't allowed in a voice pack") from None

    def persistent_load(self, pid):
        kind, storage_type, key, _device, _numel = pid
        if kind != "storage" or storage_type != _FLOAT_STORAGE:
            raise pickle.UnpicklingError(f"unexpected storage in a voice pack: {pid!r}")
        return self._read_storage(key)


def load_pack(path: Path) -> np.ndarray:
    """The pack as float32, shaped (510, 1, 256): a style per phoneme count."""
    with zipfile.ZipFile(path) as z:
        pickles = [n for n in z.namelist() if n.endswith("/data.pkl")]
        if len(pickles) != 1:
            raise pickle.UnpicklingError(f"{path} isn't a voice pack")
        root = pickles[0].removesuffix("data.pkl")

        def read_storage(key: str) -> np.ndarray:
            return np.frombuffer(z.read(f"{root}data/{key}"), dtype="<f4")

        with z.open(pickles[0]) as f:
            pack = _Unpickler(f, read_storage).load()
    if not isinstance(pack, np.ndarray):
        raise pickle.UnpicklingError(f"{path} doesn't hold a tensor")
    return pack.astype(np.float32, copy=False)
