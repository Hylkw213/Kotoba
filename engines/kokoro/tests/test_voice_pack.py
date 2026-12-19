"""Reading `torch.save` voice packs without torch. The files are made here
with stand-ins for torch's classes, in the same zip + pickle layout."""

import io
import os
import pickle
import sys
import types
import zipfile

import numpy as np
import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from kokoro.voice_pack import load_pack  # noqa: E402


@pytest.fixture
def save(monkeypatch, tmp_path):
    torch, utils = types.ModuleType("torch"), types.ModuleType("torch._utils")

    def _rebuild_tensor_v2():
        pass

    FloatStorage = type("FloatStorage", (), {"__module__": "torch"})
    _rebuild_tensor_v2.__module__ = "torch._utils"
    _rebuild_tensor_v2.__qualname__ = "_rebuild_tensor_v2"
    torch.FloatStorage, torch._utils, utils._rebuild_tensor_v2 = FloatStorage, utils, _rebuild_tensor_v2
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setitem(sys.modules, "torch._utils", utils)

    class Storage:
        pass

    class Tensor:
        def __init__(self, shape, stride):
            self.args = (Storage(), 0, shape, stride, False, None)

        def __reduce__(self):
            return _rebuild_tensor_v2, self.args

    class Pickler(pickle.Pickler):
        def persistent_id(self, obj):
            return ("storage", FloatStorage, "0", "cpu", 0) if isinstance(obj, Storage) else None

    def _save(data, obj=None, stride=None):
        shape = data.shape
        stride = stride or tuple(s // data.itemsize for s in data.strides)
        buf = io.BytesIO()
        Pickler(buf, protocol=2).dump(Tensor(shape, stride) if obj is None else obj)
        path = tmp_path / "v.pt"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("v/data.pkl", buf.getvalue())
            z.writestr("v/data/0", data.tobytes())
        return path

    return _save


def test_reads_shape_and_values(save):
    data = np.arange(510 * 256, dtype=np.float32).reshape(510, 1, 256)
    pack = load_pack(save(data))
    assert pack.dtype == np.float32
    assert np.array_equal(pack, data)
    blend = 0.25 * pack + 0.75 * pack  # how VoiceStore mixes blends
    assert blend.dtype == np.float32


def test_refuses_code_and_other_shapes_of_file(save, tmp_path):
    data = np.zeros((2, 3), np.float32)
    with pytest.raises(pickle.UnpicklingError, match="isn't allowed"):
        load_pack(save(data, obj=os.getcwd))
    with pytest.raises(pickle.UnpicklingError, match="tensor"):
        load_pack(save(data, obj=[1]))
    with pytest.raises(pickle.UnpicklingError, match="contiguous"):
        load_pack(save(data, stride=(1, 2)))
    bad = tmp_path / "bad.pt"
    bad.write_bytes(b"<html>not found</html>")
    with pytest.raises(zipfile.BadZipFile):
        load_pack(bad)
