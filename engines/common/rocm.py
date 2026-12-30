"""Attention kernels on AMD cards (ROCm).

Every engine uses PyTorch's standard attention on ROCm, not the AOTriton
"flash"/"memory-efficient" kernels. Those are experimental on consumer
cards (gfx11, gfx12; `TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL` turned them
on until December 2026), and with them a Zonos engine hung an RX 7900 XT
(gfx1100, ROCm 7.2) about once an hour: the driver's reset then failed
and took the whole desktop down, three times in a day. The standard path
was 4% slower for Zonos (170 against 177 parts in 3 minutes) and ran
5 hours without a hang.

`KOTOBA_ROCM_FAST_ATTENTION=1` keeps the AOTriton kernels (for testing).
"""

from __future__ import annotations

import logging
import os

logger = logging.getLogger("engine.rocm")


def use_standard_attention(torch_module=None) -> bool:
    """Turns the AOTriton attention kernels off on a ROCm torch. Returns
    True when it did. A no-op on CUDA/CPU torch, without torch, or with
    `KOTOBA_ROCM_FAST_ATTENTION` set."""
    if os.environ.get("KOTOBA_ROCM_FAST_ATTENTION"):
        return False
    torch = torch_module
    if torch is None:
        try:
            import torch  # pyright: ignore[reportMissingImports] -- heavy; only engines that have it pay
        except (ImportError, OSError):  # not there, or a library of it is missing
            return False
    if not getattr(torch.version, "hip", None):
        return False
    torch.backends.cuda.enable_flash_sdp(False)
    torch.backends.cuda.enable_mem_efficient_sdp(False)
    logger.info("ROCm: standard attention (AOTriton flash/memory-efficient kernels off)")
    return True
