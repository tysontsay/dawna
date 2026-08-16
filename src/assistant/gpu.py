"""GPU pinning and CUDA DLL discovery.

This machine has two GPUs; the assistant must only ever touch the compute
card (RTX 3060, 12GB) and leave the display card (RTX 3060 Ti) alone.

apply_gpu_pinning() must run before the first CUDA initialization (i.e.
before a WhisperModel is constructed). It masks CUDA down to the single GPU
named in config ("gpu.cuda_visible_devices", a "GPU-..." UUID). After
masking, that card becomes CUDA device 0 inside this process, which is why
the transcriber always uses device_index=0.

add_nvidia_dll_dirs() makes the pip-installed cuBLAS/cuDNN wheels
(nvidia-cublas-cu12, nvidia-cudnn-cu12) loadable by CTranslate2 on Windows,
so no system-wide CUDA Toolkit install is required.
"""

import os
import site
import subprocess
from pathlib import Path


def apply_gpu_pinning(cfg: dict) -> None:
    visible = cfg.get("gpu", {}).get("cuda_visible_devices")
    # PCI_BUS_ID makes numeric indices match nvidia-smi output; harmless when
    # pinning by UUID, essential if someone puts an index in the config.
    os.environ.setdefault("CUDA_DEVICE_ORDER", "PCI_BUS_ID")
    if visible not in (None, ""):
        os.environ["CUDA_VISIBLE_DEVICES"] = str(visible)


def add_nvidia_dll_dirs() -> list[str]:
    added = []
    candidates = set()
    for base in site.getsitepackages() + [site.getusersitepackages()]:
        nvidia_dir = Path(base) / "nvidia"
        if nvidia_dir.is_dir():
            for sub in nvidia_dir.iterdir():
                bin_dir = sub / "bin"
                if bin_dir.is_dir():
                    candidates.add(bin_dir)
    for bin_dir in sorted(candidates):
        # Both mechanisms are required. add_dll_directory covers DLLs the
        # loader resolves for us, but CTranslate2 loads cuBLAS lazily at the
        # first encode() via a plain LoadLibrary that only searches PATH — so
        # without the PATH entry the model loads fine and then dies mid-
        # transcription with "cublas64_12.dll is not found or cannot be loaded".
        os.add_dll_directory(str(bin_dir))
        os.environ["PATH"] = str(bin_dir) + os.pathsep + os.environ["PATH"]
        added.append(str(bin_dir))
    return added


def list_gpus() -> str:
    """Human-readable GPU list from nvidia-smi (for diagnostics)."""
    try:
        return subprocess.run(
            ["nvidia-smi", "-L"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        return f"nvidia-smi unavailable: {exc}"
