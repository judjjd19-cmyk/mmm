"""One-time pinned CUDA compiler bootstrap for Colab source-build fallback.

Never called when a verified prebuilt/Drive native server is available.
CUDA 13 Turing (SM75) support is retained; do not alter the active PyTorch
CUDA runtime or install random unpinned system packages.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


# Match the CUDA 13.0 toolchain already backing Colab's torch +cu130 wheel.
_CUDA13_NVCC = ("nvidia-cuda-nvcc==13.0.88", "nvidia-cuda-cccl==13.0.85")


def ensure_native_cuda_compiler(torch) -> str:
    """Locate/install a compiler without touching the loaded CUDA runtime."""
    existing = shutil.which("nvcc")
    if existing:
        return existing
    cuda_version = str(getattr(getattr(torch, "version", None), "cuda", "") or "")
    if not cuda_version.startswith("13.0"):
        raise RuntimeError(
            "CUDA_NVCC_UNAVAILABLE: Colab is missing nvcc and no pinned "
            f"toolchain bootstrap is defined for torch CUDA {cuda_version!r}"
        )
    root = (Path.home() / ".cache" / "mmm" / "cuda-toolchain-13.0").resolve()
    compiler = root / "nvidia" / "cuda_nvcc" / "bin" / "nvcc"
    if not compiler.is_file():
        root.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            [
                sys.executable, "-m", "pip", "install",
                "--disable-pip-version-check", "--no-deps",
                "--only-binary=:all:", "--target", str(root),
                *_CUDA13_NVCC,
            ],
            check=True,
            timeout=300,
        )
    if not compiler.is_file():
        raise RuntimeError(
            "CUDA_NVCC_UNAVAILABLE: NVIDIA CUDA compiler wheel was installed "
            "but its nvcc executable is missing"
        )
    compiler.chmod(compiler.stat().st_mode | 0o111)
    os.environ["PATH"] = str(compiler.parent) + os.pathsep + os.environ.get("PATH", "")
    os.environ["CUDACXX"] = str(compiler)
    if shutil.which("nvcc") is None:
        raise RuntimeError("CUDA_NVCC_UNAVAILABLE: compiler remains unreachable")
    print("native llama-server: pinned CUDA 13.0 compiler available", flush=True)
    return str(compiler)
