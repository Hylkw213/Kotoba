from types import SimpleNamespace

from common import rocm


class FakeBackends:
    def __init__(self):
        self.flash = self.mem_efficient = True

    def enable_flash_sdp(self, on):
        self.flash = on

    def enable_mem_efficient_sdp(self, on):
        self.mem_efficient = on


def fake_torch(hip):
    return SimpleNamespace(version=SimpleNamespace(hip=hip), backends=SimpleNamespace(cuda=FakeBackends()))


def test_rocm_torch_gets_standard_attention(monkeypatch):
    monkeypatch.delenv("KOTOBA_ROCM_FAST_ATTENTION", raising=False)
    torch = fake_torch("7.2.53211")
    assert rocm.use_standard_attention(torch) is True
    assert torch.backends.cuda.flash is False and torch.backends.cuda.mem_efficient is False


def test_cuda_or_cpu_torch_is_left_alone(monkeypatch):
    monkeypatch.delenv("KOTOBA_ROCM_FAST_ATTENTION", raising=False)
    torch = fake_torch(None)
    assert rocm.use_standard_attention(torch) is False
    assert torch.backends.cuda.flash is True


def test_the_override_keeps_the_fast_kernels(monkeypatch):
    monkeypatch.setenv("KOTOBA_ROCM_FAST_ATTENTION", "1")
    torch = fake_torch("7.2")
    assert rocm.use_standard_attention(torch) is False
    assert torch.backends.cuda.flash is True


def test_a_torch_that_cannot_be_loaded_is_no_torch(monkeypatch):
    """The backend's own import then says so: the card can't be used."""
    import builtins

    real = builtins.__import__

    def broken(name, *args, **kwargs):
        if name == "torch":
            raise OSError("libamdhip64.so: cannot open shared object file")
        return real(name, *args, **kwargs)

    monkeypatch.delenv("KOTOBA_ROCM_FAST_ATTENTION", raising=False)
    monkeypatch.setattr(builtins, "__import__", broken)
    assert rocm.use_standard_attention() is False
