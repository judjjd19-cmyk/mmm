from __future__ import annotations

"""User-owned persistent Colab cache for verified native and Gradle build inputs.

This module never invokes a CI runner, contacts a repository host, or executes a
binary.  The caller independently validates the restored native executable.
"""

import ast
import hashlib
import json
import os
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

MAX_NATIVE_CACHE_BYTES = 750 * 1024 * 1024


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _pins() -> tuple[dict[str, str], dict[str, str]]:
    source = Path(__file__).resolve().parents[1] / "minecraft_mod_ai" / "verified_scaffold_registry.py"
    tree = ast.parse(source.read_text(encoding="utf-8"))
    result = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id in {"GRADLE_DISTRIBUTION_SHA256S", "GRADLE_WRAPPER_SHA256S"}:
                result[target.id] = ast.literal_eval(node.value)
    return result["GRADLE_DISTRIBUTION_SHA256S"], result["GRADLE_WRAPPER_SHA256S"]


def _copy_verified(source: Path, dest: Path, expected: str) -> bool:
    if not source.is_file() or source.is_symlink() or not re.fullmatch(r"[0-9a-f]{64}", expected):
        return False
    if dest.is_file() and not dest.is_symlink() and _sha256(dest) == expected:
        return False
    if _sha256(source) != expected:
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    staging = dest.with_name(dest.name + ".mmm-staging")
    try:
        shutil.copyfile(source, staging)
        if _sha256(staging) != expected:
            raise RuntimeError("verified cache copy checksum mismatch")
        os.replace(staging, dest)
    finally:
        staging.unlink(missing_ok=True)
    return True


def restore_gradle_archives(drive_root: Path) -> list[str]:
    """Restore only official SHA-256 pinned Gradle distributions/wrapper JARs."""
    dist_pins, wrapper_pins = _pins()
    drive_root = Path(drive_root)
    build_root = Path(os.environ.get("MMM_GRADLE_CACHE_DIR", Path.home()/".cache/mmm/production-gradle"))
    jar_root = Path(os.environ.get("MMM_GRADLE_WRAPPER_CACHE_DIR", Path.home()/".cache/mmm/gradle-wrapper"))
    restored = []
    for version, sha in dist_pins.items():
        name = f"gradle-{version}-bin.zip"
        if _copy_verified(drive_root / "gradle" / name, build_root / name, sha):
            restored.append(name)
    for version, sha in wrapper_pins.items():
        name = f"gradle/{version}/gradle-wrapper.jar"
        if _copy_verified(drive_root / name, jar_root / version / "gradle-wrapper.jar", sha):
            restored.append(name)
    return restored


def save_gradle_archives(drive_root: Path) -> list[str]:
    dist_pins, wrapper_pins = _pins()
    drive_root = Path(drive_root)
    build_root = Path(os.environ.get("MMM_GRADLE_CACHE_DIR", Path.home()/".cache/mmm/production-gradle"))
    jar_root = Path(os.environ.get("MMM_GRADLE_WRAPPER_CACHE_DIR", Path.home()/".cache/mmm/gradle-wrapper"))
    saved = []
    for version, sha in dist_pins.items():
        name = f"gradle-{version}-bin.zip"
        if _copy_verified(build_root / name, drive_root / "gradle" / name, sha):
            saved.append(name)
    for version, sha in wrapper_pins.items():
        name = f"gradle/{version}/gradle-wrapper.jar"
        if _copy_verified(jar_root / version / "gradle-wrapper.jar", drive_root / name, sha):
            saved.append(name)
    return saved


def _key(cuda_arch: str, source_ref: str) -> str:
    if not re.fullmatch(r"[0-9]{2,3}", str(cuda_arch)):
        raise ValueError("invalid CUDA architecture")
    if not re.fullmatch(r"[0-9a-f]{40}", str(source_ref)):
        raise ValueError("invalid pinned source commit")
    return f"llama-{source_ref[:12]}-sm{cuda_arch}-linux-x86_64"


def _native_archive(drive_root: Path, key: str) -> Path:
    return Path(drive_root) / "native" / (key + ".zip")


def save_native_archive(drive_root: Path, *, binary: Path, cuda_arch: str, source_ref: str) -> Path:
    """Save a runtime-verified binary and every adjacent shared library to Drive.

    The caller must have already checked the binary version and CUDA backend.
    Manifest checksums defend transport integrity, not binary trust; on restore the
    caller MUST re-run its native version/CUDA verification.
    """
    key = _key(cuda_arch, source_ref)
    binary = Path(binary)
    if binary.name != "llama-server" or not binary.is_file():
        raise ValueError("native binary is missing or not llama-server")
    libdir = binary.parent.resolve()
    source_files = {}
    total = 0
    for p in sorted(libdir.iterdir()):
        if p.name != "llama-server" and ".so" not in p.name:
            continue
        if not p.is_file() or not p.resolve().is_relative_to(libdir):
            continue
        total += p.stat().st_size
        if total > MAX_NATIVE_CACHE_BYTES:
            raise RuntimeError("native cache exceeds size cap")
        source_files[f"bin/{p.name}"] = p
    if "bin/llama-server" not in source_files or not any("ggml-cuda.so" in s for s in source_files):
        raise ValueError("native CUDA server/library incomplete")
    manifest = {"schema": "mmm-user-colab-native-v1", "key": key,
                "source_ref": source_ref, "cuda_arch": cuda_arch,
                "files": {name: _sha256(p) for name, p in source_files.items()}}
    dest = _native_archive(drive_root, key)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        # Keep a verified existing archive immutable instead of rewriting each run.
        receipt = dest.with_name(dest.name + ".sha256")
        if receipt.is_file() and receipt.read_text().strip() == _sha256(dest):
            return dest
    with tempfile.TemporaryDirectory(prefix="mmm-native-bake-") as workspace:
        staging = Path(workspace) / dest.name
        with zipfile.ZipFile(staging, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=2, allowZip64=True) as archive:
            archive.writestr("manifest.json", json.dumps(manifest, sort_keys=True))
            for name, p in source_files.items():
                archive.write(p, name)
        checksum = _sha256(staging)
        partial = dest.with_name(dest.name + ".uploading")
        try:
            shutil.copyfile(staging, partial)
            if _sha256(partial) != checksum:
                raise RuntimeError("Drive cache upload checksum mismatch")
            os.replace(partial, dest)
            dest.with_name(dest.name + ".sha256").write_text(checksum + "\n", encoding="ascii")
        finally:
            partial.unlink(missing_ok=True)
    return dest


def restore_native_archive(drive_root: Path, *, cuda_arch: str, source_ref: str) -> Path | None:
    key = _key(cuda_arch, source_ref)
    archive = _native_archive(drive_root, key)
    receipt = archive.with_name(archive.name + ".sha256")
    if not archive.is_file() or not receipt.is_file():
        return None
    sha = receipt.read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[0-9a-f]{64}", sha) or _sha256(archive) != sha:
        raise RuntimeError("persistent native cache archive checksum mismatch")
    dest = Path(os.environ.get("MMM_NATIVE_RUNTIME_CACHE_DIR", "/content/mmm-verified-native")) / key
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_symlink():
        raise RuntimeError("native cache destination must not be a symlink")
    with zipfile.ZipFile(archive) as stored:
        records = stored.infolist()
        names = [entry.filename for entry in records]
        if len(names) != len(set(names)) or "manifest.json" not in names or len(records) > 80:
            raise RuntimeError("invalid native cache entries")
        manifest = json.loads(stored.read("manifest.json"))
        if manifest.get("schema") != "mmm-user-colab-native-v1" or manifest.get("key") != key:
            raise RuntimeError("native cache key mismatch")
        file_hashes = manifest.get("files")
        if not isinstance(file_hashes, dict) or set(file_hashes) != set(names) - {"manifest.json"}:
            raise RuntimeError("native cache file manifest mismatch")
        if "bin/llama-server" not in file_hashes or not any("ggml-cuda.so" in s for s in file_hashes):
            raise RuntimeError("native CUDA runtime incomplete")
        total = sum(info.file_size for info in records)
        if total > MAX_NATIVE_CACHE_BYTES:
            raise RuntimeError("native cache archive exceeds size cap")
        with tempfile.TemporaryDirectory(prefix="mmm-cache-unpack-", dir=dest.parent) as tmp:
            stage = Path(tmp) / "bundle"
            for entry in records:
                name = entry.filename
                if name == "manifest.json":
                    continue
                parts = Path(name).parts
                if len(parts) != 2 or parts[0] != "bin" or entry.is_dir():
                    raise RuntimeError("unsafe native cache entry")
                if not re.fullmatch(r"[0-9a-f]{64}", file_hashes[name]):
                    raise RuntimeError("invalid file digest")
                candidate = stage / name
                candidate.parent.mkdir(parents=True, exist_ok=True)
                with stored.open(entry) as incoming, candidate.open("wb") as outfile:
                    digest = hashlib.sha256()
                    for chunk in iter(lambda: incoming.read(1024 * 1024), b""):
                        digest.update(chunk)
                        outfile.write(chunk)
                if digest.hexdigest() != file_hashes[name]:
                    raise RuntimeError("native cache member checksum mismatch")
                candidate.chmod(0o755 if name == "bin/llama-server" else 0o644)
            dest.parent.mkdir(parents=True, exist_ok=True)
            if dest.exists():
                shutil.rmtree(dest)
            os.replace(stage, dest)
    return dest / "bin" / "llama-server"
