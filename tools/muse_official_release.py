"""Verified upstream Muse CUDA binary distribution (never used by Qwen).

Release b13741, commit 96585a55b40f7262bffabb0093e13ed3de24f4e7.
API asset SHA256 and exact sizes pinned; source release.yml uses CUDA 12.8.2
and broad default ggml-cuda architectures (75/80 virtual, 89 real).
Runtime validates driver/PTX compatibility before loading models.
"""
from __future__ import annotations

import ctypes
import hashlib
import os
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Callable

SOURCE_REF = "96585a55b40f7262bffabb0093e13ed3de24f4e7"
RELEASE_TAG = "b13741"
BASE = "https://github.com/ggml-org/llama.cpp/releases/download/b13741/"
BINARY = ("llama-b13741-bin-ubuntu-cuda-12.8-x64.tar.gz", 245202865,
          "3b8bcc7f9eda2ae8e71d3abf5ef0f81eec690686f38a65321aa19e946e6e5742")
RUNTIME = ("cudart-llama-b13741-bin-ubuntu-cuda-12.8-x64.tar.gz", 594379593,
           "89720639b2c13698f404bb3898287c35f294dcce16539756d8457376edcad904")
SUPPORTED_ARCHES = frozenset({"75", "80", "89"})
_MAX_EXTRACTED = 4 * 1024**3

def _verify_archive(path: Path, size: int, digest: str) -> None:
    if path.stat().st_size != size:
        raise RuntimeError("Muse official release archive size mismatch: " + path.name)
    h=hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda:f.read(1024*1024),b""):
            h.update(block)
    if h.hexdigest() != digest:
        raise RuntimeError("Muse official release archive SHA256 mismatch: " + path.name)

def _download_asset(cache: Path, asset: tuple[str,int,str]) -> Path:
    name,size,digest=asset
    path=cache/name
    if path.exists():
        _verify_archive(path,size,digest)
        return path
    with tempfile.TemporaryDirectory(prefix="download-",dir=cache) as d:
        tmp=Path(d)/name
        req=urllib.request.Request(BASE+name,headers={"User-Agent":"MMM-pinned-Muse-runtime"})
        with urllib.request.urlopen(req,timeout=120) as response,tmp.open("xb") as out:
            copied=0
            while True:
                block=response.read(1024*1024)
                if not block:
                    break
                copied+=len(block)
                if copied>size:
                    raise RuntimeError("Muse official release exceeds pinned size")
                out.write(block)
        _verify_archive(tmp,size,digest)
        # A concurrent process may finish the same immutable object.
        if path.exists():
            _verify_archive(path,size,digest)
        else:
            os.replace(tmp,path)
    return path

def _extract_selected(archive: Path,dest: Path,root: str,*,runtime: bool) -> dict[str,str]:
    """Extract only exact first-level runtime files, with verified same-root aliases."""
    hashes: dict[str,str]={}
    aliases: dict[str,str]={}
    total=0
    with tarfile.open(archive,"r:gz") as tar:
        for m in tar:
            p=PurePosixPath(m.name)
            if p.is_absolute() or ".." in p.parts or not p.parts or p.parts[0]!=root:
                raise RuntimeError("unsafe official archive path: "+m.name)
            if len(p.parts)!=2:
                continue
            name=p.name
            if name.startswith("libcuda.so"):
                raise RuntimeError("CUDA driver stubs are forbidden")
            allowed=(bool(re.fullmatch(r"lib(?:cudart|cublas|cublasLt)\.so(?:\.[\w.]+)?",name))
                     if runtime else name=="llama-server" or bool(re.fullmatch(r"lib[\w+-]+\.so(?:\.[\w.]+)?",name)))
            if not allowed:
                continue
            if name in hashes or name in aliases or (dest/name).exists():
                raise RuntimeError("duplicate official runtime file: "+name)
            if m.issym():
                target=PurePosixPath(m.linkname)
                if target.is_absolute() or len(target.parts)!=1 or target.name in {".",".."}:
                    raise RuntimeError("unsafe official archive alias: "+name)
                aliases[name]=target.name
                continue
            if not m.isfile():
                raise RuntimeError("unsafe official archive member: "+name)
            total+=m.size
            if total>_MAX_EXTRACTED:
                raise RuntimeError("official archive exceeds extraction bound")
            h=hashlib.sha256()
            stream=tar.extractfile(m)
            assert stream is not None
            with stream,(dest/name).open("xb") as out:
                for block in iter(lambda:stream.read(1024*1024),b""):
                    h.update(block)
                    out.write(block)
            (dest/name).chmod(0o755 if name=="llama-server" else 0o644)
            hashes[name]=h.hexdigest()
    for name in aliases:
        target=aliases[name]
        visited={name}
        while target in aliases:
            if target in visited:
                raise RuntimeError("unsafe official archive alias cycle")
            visited.add(target)
            target=aliases[target]
        if target not in hashes:
            raise RuntimeError("unsafe official archive alias target: "+name)
        (dest/name).symlink_to(target)
    return hashes

def _check_driver() -> None:
    # SM75 and SM80 in this release are virtual architectures: CUDA 12.8
    # PTX JIT requires a driver supporting that toolkit, not merely CUDA 12.x.
    try:
        lib=ctypes.CDLL("libcuda.so.1")
        version=ctypes.c_int()
        if lib.cuInit(0)!=0 or lib.cuDriverGetVersion(ctypes.byref(version))!=0:
            raise RuntimeError("CUDA driver initialization failed")
        if version.value<12080:
            raise RuntimeError(f"CUDA driver API {version.value} < 12080; official CUDA 12.8 PTX JIT cannot be guaranteed")
    except OSError as exc:
        raise RuntimeError("CUDA driver missing for official Muse runtime") from exc

def ensure_official_muse_server(*,cuda_arch: str,source_ref: str,verify: Callable[[Path],tuple[bool,str]]) -> str:
    if source_ref!=SOURCE_REF or cuda_arch not in SUPPORTED_ARCHES:
        raise RuntimeError("official Muse runtime does not support requested source/architecture")
    if platform.system()!="Linux" or platform.machine().lower() not in {"x86_64","amd64"}:
        raise RuntimeError("official Muse CUDA release requires Linux x86_64")
    _check_driver()
    cache=Path.home()/".cache"/"mmm"/"llama-server"/"native-muse-b13741-cuda12.8-official"
    cache.mkdir(parents=True,exist_ok=True)
    binary_archive=_download_asset(cache,BINARY)
    runtime_archive=_download_asset(cache,RUNTIME)
    # Re-extract from authenticated bytes, never trust a previous unverified tree.
    stage=Path(tempfile.mkdtemp(prefix="verified-install-",dir=cache))
    old=os.environ.get("LD_LIBRARY_PATH","")
    try:
        hashes=_extract_selected(binary_archive,stage,"llama-b13741",runtime=False)
        hashes.update(_extract_selected(runtime_archive,stage,"cudart-llama-b13741-bin-ubuntu-cuda-12.8-x64",runtime=True))
        # One durable install per release, no accumulating extracted versions.
        installed=cache/"installed"
        if installed.exists():
            if not installed.is_dir() or installed.is_symlink():
                raise RuntimeError("official Muse cache path is not a safe directory")
            if {p.name for p in installed.iterdir()}!={p.name for p in stage.iterdir()}:
                raise RuntimeError("official Muse installed cache differs from verified archive")
            for f in stage.iterdir():
                other=installed/f.name
                if f.is_symlink():
                    if not other.is_symlink() or os.readlink(other)!=os.readlink(f):
                        raise RuntimeError("official Muse cache alias mismatch")
                else:
                    if not other.is_file() or other.is_symlink():
                        raise RuntimeError("official Muse cache file mismatch")
                    digest=hashlib.sha256()
                    with other.open("rb") as stream:
                        for block in iter(lambda:stream.read(1024*1024),b""):
                            digest.update(block)
                    if digest.hexdigest()!=hashes[f.name]:
                        raise RuntimeError("official Muse cache digest mismatch")
            shutil.rmtree(stage)
            stage=None
        else:
            os.replace(stage,installed)
            stage=None
        server=installed/"llama-server"
        if not server.is_file() or not any(installed.glob("libggml-cuda.so*")):
            raise RuntimeError("official Muse release CUDA/server missing")
        os.environ["LD_LIBRARY_PATH"]=str(installed)+(":"+old if old else "")
        ldd=shutil.which("ldd")
        if not ldd:
            raise RuntimeError("ldd not available to validate official Muse linkage")
        linked=subprocess.run([ldd,str(server)],capture_output=True,text=True,timeout=20)
        if linked.returncode or "not found" in linked.stdout+linked.stderr:
            raise RuntimeError("official Muse shared-library linkage failed")
        ok,detail=verify(server)
        if not ok:
            raise RuntimeError("official Muse version verification: "+detail)
        devices=subprocess.run([str(server),"--list-devices"],capture_output=True,text=True,timeout=60)
        if devices.returncode or not re.search(r"\bCUDA\d+\b",devices.stdout+devices.stderr):
            raise RuntimeError("official Muse CUDA device enumeration failed")
        os.environ["MMM_LLAMA_SERVER_DISTRIBUTION"]="official-b13741-cuda12.8"
        return str(server.resolve())
    except BaseException:
        os.environ["LD_LIBRARY_PATH"]=old
        if stage is not None:
            shutil.rmtree(stage)
        raise
