from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

BUNDLE_SCHEMA_VERSION = "mmm/native-llama-cuda-bundle-v4-immutable"
QWEN4_LLAMA_SOURCE_REF = "1579b02545274244eb159d204218d8dfab37baf0"


def bundle_name_prefix(source_ref: str) -> str:
    return f"llama-{source_ref[:7]}-cuda12.4-max"


def bundle_release_tag(source_ref: str) -> str:
    return f"native-{bundle_name_prefix(source_ref)}-v4-immutable"


BUNDLE_RELEASE_TAG = bundle_release_tag(QWEN4_LLAMA_SOURCE_REF)
BUNDLE_NAME_PREFIX = bundle_name_prefix(QWEN4_LLAMA_SOURCE_REF)
BUNDLE_RELEASE_BASE = (
    "https://gitlab.com/api/v4/projects/88654908/packages/generic/"
    "mmm-native-llama/" + BUNDLE_RELEASE_TAG
)
SUPPORTED_CUDA_ARCHES = frozenset({"75", "80", "89"})
MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
CACHE_RECEIPT_NAME = ".archive.sha256"

# The immutable bundle is built against CUDA 12.4.1. Colab may ship torch
# built against CUDA 13, whose user-space libraries have different SONAMEs.
# These are NVIDIA's Linux x86_64 wheels; never replace the host driver or torch.
_CUDA12_WHEELS = (
    (
        "nvidia-cuda-runtime-cu12==12.4.127",
        "64403288fa2136ee8e467cdc9c9427e0434110899d07c779f25b5c068934faa5",
        Path("nvidia/cuda_runtime/lib"),
        frozenset({"libcudart.so.12"}),
    ),
    (
        "nvidia-cublas-cu12==12.4.5.8",
        "2fc8da60df463fdefa81e323eef2e36489e1c94335b5358bcb38360adf75ac9b",
        Path("nvidia/cublas/lib"),
        frozenset({"libcublas.so.12", "libcublasLt.so.12"}),
    ),
)


class NativeLinkageError(RuntimeError):
    """A validated bundle cannot link on this host."""


def _env_enabled(name: str, default: bool = True) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _asset_name(cuda_arch: str, *, source_ref: str = QWEN4_LLAMA_SOURCE_REF) -> str:
    return f"{bundle_name_prefix(source_ref)}-sm{cuda_arch}-linux-x86_64.tar.gz"


def _archive_url(cuda_arch: str, *, source_ref: str = QWEN4_LLAMA_SOURCE_REF) -> str:
    override = os.environ.get("MMM_LLAMA_PREBUILT_URL", "").strip()
    if override:
        return override
    return f"https://gitlab.com/api/v4/projects/88654908/packages/generic/mmm-native-llama/{bundle_release_tag(source_ref)}/{_asset_name(cuda_arch, source_ref=source_ref)}"


def _cache_root(*, source_ref: str = QWEN4_LLAMA_SOURCE_REF) -> Path:
    override = os.environ.get("MMM_LLAMA_PREBUILT_CACHE_DIR", "").strip()
    if override:
        return (Path(override).expanduser() / bundle_release_tag(source_ref)).resolve() if source_ref != QWEN4_LLAMA_SOURCE_REF else Path(override).expanduser().resolve()
    return (
        Path.home() / ".cache" / "mmm" / "llama-server" / bundle_release_tag(source_ref)
    ).resolve()


def _download(url: str, destination: Path) -> None:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "M.M.M-Colab-native-llama/3",
            "Cache-Control": "no-cache",
            "Pragma": "no-cache",
        },
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(request, timeout=120) as response, destination.open(
        "wb"
    ) as out:
        content_length = response.headers.get("Content-Length")
        if content_length:
            try:
                if int(content_length) > MAX_ARCHIVE_BYTES:
                    raise RuntimeError(
                        "prebuilt archive exceeds the configured size limit"
                    )
            except ValueError:
                pass
        copied = 0
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            copied += len(chunk)
            if copied > MAX_ARCHIVE_BYTES:
                raise RuntimeError("prebuilt archive exceeds the configured size limit")
            out.write(chunk)


def _read_expected_sha256(url: str, destination: Path) -> str:
    _download(url + ".sha256", destination)
    token = destination.read_text(encoding="utf-8").strip().split()[0].lower()
    if len(token) != 64 or any(ch not in "0123456789abcdef" for ch in token):
        raise RuntimeError("prebuilt checksum file is malformed")
    return token


def _read_cache_receipt(install_dir: Path) -> str | None:
    path = install_dir / CACHE_RECEIPT_NAME
    try:
        token = path.read_text(encoding="utf-8").strip().split()[0].lower()
    except Exception:
        return None
    if len(token) != 64 or any(ch not in "0123456789abcdef" for ch in token):
        return None
    return token


def _write_cache_receipt(install_dir: Path, archive_sha256: str) -> None:
    (install_dir / CACHE_RECEIPT_NAME).write_text(
        archive_sha256.lower() + "\n",
        encoding="utf-8",
    )


def _published_archive_sha256(url: str, cache_parent: Path) -> str | None:
    """Return the published immutable bundle SHA when the registry is reachable.

    A temporary network failure must not make an already cryptographically validated
    local bundle unusable. When the checksum endpoint is reachable, it is authoritative
    for the immutable release generation and must agree with the local cache receipt.
    """

    try:
        with tempfile.TemporaryDirectory(
            prefix="native-llama-checksum-",
            dir=cache_parent,
        ) as temporary:
            checksum = Path(temporary) / "bundle.sha256"
            return _read_expected_sha256(url, checksum)
    except Exception:
        return None


def _safe_extract(archive: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()
    with tarfile.open(archive, "r:gz") as tar:
        members = tar.getmembers()
        for member in members:
            if member.issym() or member.islnk() or member.isdev():
                raise RuntimeError(f"unsafe prebuilt archive member: {member.name}")
            member_path = Path(member.name)
            if member_path.is_absolute() or ".." in member_path.parts:
                raise RuntimeError(f"unsafe prebuilt archive path: {member.name}")
            resolved = (root / member_path).resolve()
            if not resolved.is_relative_to(root):
                raise RuntimeError(f"unsafe prebuilt archive path: {member.name}")
            if not (member.isdir() or member.isfile()):
                raise RuntimeError(
                    f"unsupported prebuilt archive member: {member.name}"
                )
        tar.extractall(root, members=members)


def _load_manifest(root: Path) -> dict[str, object]:
    path = root / "manifest.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise RuntimeError(
            "prebuilt native llama manifest is missing or invalid"
        ) from exc
    if not isinstance(payload, dict):
        raise RuntimeError("prebuilt native llama manifest must be an object")
    return payload


def _bundle_path(root: Path, relative: str, *, kind: str) -> Path:
    member = Path(relative)
    if member.is_absolute() or ".." in member.parts or not member.parts:
        raise RuntimeError(f"prebuilt native llama {kind} path is unsafe: {relative}")
    if len(member.parts) != 2 or member.parts[0] != "bin":
        raise RuntimeError(
            f"prebuilt native llama {kind} path must be a direct bin/ member: {relative}"
        )
    path = root / member
    if not path.parent.resolve().is_relative_to(root):
        raise RuntimeError(f"prebuilt native llama {kind} path escapes bundle: {relative}")
    return path


def _materialize_aliases(
    root: Path,
    manifest: dict[str, object],
    files: dict[str, object],
) -> None:
    raw_aliases = manifest.get("aliases", {})
    if raw_aliases is None:
        return
    if not isinstance(raw_aliases, dict):
        raise RuntimeError("prebuilt native llama aliases must be an object")
    for relative, target_relative in sorted(raw_aliases.items()):
        if not isinstance(relative, str) or not isinstance(target_relative, str):
            raise RuntimeError("prebuilt native llama alias entry is invalid")
        if relative in files:
            raise RuntimeError(f"prebuilt native llama alias shadows a file: {relative}")
        if target_relative not in files:
            raise RuntimeError(
                f"prebuilt native llama alias target is not a verified file: {relative} -> {target_relative}"
            )
        alias = _bundle_path(root, relative, kind="alias")
        target = _bundle_path(root, target_relative, kind="alias target")
        if not target.is_file() or target.is_symlink():
            raise RuntimeError(
                f"prebuilt native llama alias target is unavailable: {target_relative}"
            )
        expected_link = os.path.relpath(target, start=alias.parent)
        if alias.is_symlink():
            current = os.readlink(alias)
            if current != expected_link:
                raise RuntimeError(
                    f"prebuilt native llama alias mismatch: {relative} -> {current}"
                )
        if alias.exists():
            if not alias.is_symlink():
                continue
            raise RuntimeError(
                f"prebuilt native llama alias path is occupied by a regular file: {relative}"
            )
        try:
            alias.symlink_to(expected_link)
        except OSError:
            shutil.copyfile(target, alias)


def _validate_bundle(root: Path, *, cuda_arch: str, source_ref: str) -> Path:
    root = root.resolve()
    manifest = _load_manifest(root)
    expected = {
        "schema_version": BUNDLE_SCHEMA_VERSION,
        "llama_source_ref": source_ref,
        "cuda_arch": cuda_arch,
        "platform": "linux-x86_64",
    }
    for key, value in expected.items():
        if str(manifest.get(key, "")) != value:
            raise RuntimeError(
                f"prebuilt native llama manifest mismatch for {key}: "
                f"expected {value!r}, found {manifest.get(key)!r}"
            )
    if manifest.get("cuda_graphs") is not True:
        raise RuntimeError(
            "prebuilt native llama manifest requires cuda_graphs=true"
        )
    if manifest.get("cuda_cub_3dot2") is not True:
        raise RuntimeError(
            "prebuilt native llama manifest requires cuda_cub_3dot2=true"
        )
    if manifest.get("cuda_fa") is not True:
        raise RuntimeError("prebuilt native llama manifest requires cuda_fa=true")
    if manifest.get("lto") is not True:
        raise RuntimeError("prebuilt native llama manifest requires lto=true")
    raw_files = manifest.get("files")
    if not isinstance(raw_files, dict) or not raw_files:
        raise RuntimeError("prebuilt native llama manifest contains no files")
    files: dict[str, object] = dict(raw_files)
    for relative, expected_digest in files.items():
        if not isinstance(relative, str) or not isinstance(expected_digest, str):
            raise RuntimeError(
                "prebuilt native llama manifest file entry is invalid"
            )
        path = _bundle_path(root, relative, kind="file")
        if path.is_symlink() or not path.is_file():
            raise RuntimeError(f"prebuilt native llama file is missing: {relative}")
        if _sha256(path) != expected_digest.lower():
            raise RuntimeError(
                f"prebuilt native llama checksum mismatch: {relative}"
            )

    _materialize_aliases(root, manifest, files)

    binary = root / "bin" / "llama-server"
    if not binary.is_file() or binary.is_symlink():
        raise RuntimeError("prebuilt native llama-server binary is missing")
    cuda_backends = [
        path
        for path in (root / "bin").glob("libggml-cuda.so*")
        if path.is_file()
    ]
    if not cuda_backends:
        raise RuntimeError("prebuilt native llama CUDA shared library is missing")
    binary.chmod(binary.stat().st_mode | 0o111)
    return binary.resolve()


def _prepend_library_path(directory: Path) -> None:
    value = str(directory.resolve())
    current = [
        part for part in os.environ.get("LD_LIBRARY_PATH", "").split(":") if part
    ]
    os.environ["LD_LIBRARY_PATH"] = ":".join(
        [value] + [part for part in current if part != value]
    )


def _cuda12_wheel_lib(
    requirement: str, digest: str, relative_lib: Path, sonames: frozenset[str]
) -> Path:
    cache = _cache_root() / "cuda12-userspace"
    target = cache / digest
    library = target / relative_lib

    def complete(directory: Path) -> bool:
        return all((directory / name).is_file() for name in sonames)

    if complete(library):
        return library
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="wheel-", dir=cache) as temporary:
        staging = Path(temporary) / "install"
        req_file = Path(temporary) / "requirements.txt"
        req_file.write_text(f"{requirement} --hash=sha256:{digest}\n", encoding="utf-8")
        subprocess.run(
            [
                sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                "--no-deps", "--only-binary=:all:", "--require-hashes",
                "--target", str(staging), "-r", str(req_file),
            ],
            check=True,
            timeout=300,
        )
        if not complete(staging / relative_lib):
            raise NativeLinkageError(f"CUDA 12 wheel is missing required libraries: {requirement}")
        try:
            staging.rename(target)
        except OSError:
            # Another installer can have populated the same immutable cache.
            if not complete(library):
                raise
    return library


def _verify_linkage(binary: Path) -> None:
    ldd = shutil.which("ldd")
    if not ldd:
        return

    def probe(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [ldd, str(binary)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
            timeout=20,
            env=env,
        )

    env = os.environ.copy()
    completed = probe(env)
    missing = set(re.findall(r"^\s*(\S+)\s+=>\s+not found\s*$", completed.stdout, re.MULTILINE))
    supported = set().union(*(item[3] for item in _CUDA12_WHEELS))
    if (
        missing and missing <= supported and platform.system() == "Linux"
        and platform.machine().lower() in {"x86_64", "amd64"}
    ):
        paths = [path for path in env.get("LD_LIBRARY_PATH", "").split(os.pathsep) if path]
        try:
            for requirement, digest, relative_lib, sonames in _CUDA12_WHEELS:
                if missing & sonames:
                    library = str(_cuda12_wheel_lib(requirement, digest, relative_lib, sonames))
                    if library not in paths:
                        paths.append(library)
        except (OSError, subprocess.SubprocessError) as exc:
            raise NativeLinkageError(
                "CUDA 12.4 user-space install failed for " + ", ".join(sorted(missing))
                + "; the existing PyTorch CUDA installation was left unchanged."
            ) from exc
        env["LD_LIBRARY_PATH"] = os.pathsep.join(paths)
        completed = probe(env)
        if completed.returncode == 0 and "not found" not in completed.stdout:
            # The version preflight and actual server inherit the verified path.
            os.environ["LD_LIBRARY_PATH"] = env["LD_LIBRARY_PATH"]
    if completed.returncode != 0 or "not found" in completed.stdout:
        tail = completed.stdout[-1600:].strip()
        raise NativeLinkageError(
            "prebuilt native llama shared-library linkage failed: " + tail
        )


def _cached_bundle(
    install_dir: Path,
    *,
    cuda_arch: str,
    source_ref: str,
    expected_archive_sha: str | None,
    verify: Callable[[Path], tuple[bool, str]],
) -> Path | None:
    try:
        if expected_archive_sha is not None:
            if _read_cache_receipt(install_dir) != expected_archive_sha:
                return None
        binary = _validate_bundle(
            install_dir,
            cuda_arch=cuda_arch,
            source_ref=source_ref,
        )
        _prepend_library_path(binary.parent)
        _verify_linkage(binary)
        ok, detail = verify(binary)
        if not ok:
            raise RuntimeError(detail)
        return binary
    except NativeLinkageError:
        # Downloading the same verified bundle again cannot fix a host ABI issue.
        raise
    except Exception:
        return None


def ensure_prebuilt_native_server(
    *,
    cuda_arch: str,
    source_ref: str,
    verify: Callable[[Path], tuple[bool, str]],
) -> str | None:
    """Install and return the verified immutable native CUDA llama-server bundle."""

    if not _env_enabled("MMM_LLAMA_PREBUILT", True):
        return None
    if platform.system() != "Linux" or platform.machine().lower() not in {
        "x86_64",
        "amd64",
    }:
        return None
    custom_url = bool(os.environ.get("MMM_LLAMA_PREBUILT_URL", "").strip())
    if cuda_arch not in SUPPORTED_CUDA_ARCHES and not custom_url:
        return None

    install_dir = (_cache_root() if source_ref == QWEN4_LLAMA_SOURCE_REF else _cache_root(source_ref=source_ref)) / f"sm{cuda_arch}"
    cache_parent = install_dir.parent
    cache_parent.mkdir(parents=True, exist_ok=True)
    url = _archive_url(cuda_arch) if source_ref == QWEN4_LLAMA_SOURCE_REF else _archive_url(cuda_arch, source_ref=source_ref)

    published_archive_sha = _published_archive_sha256(url, cache_parent)
    cached = _cached_bundle(
        install_dir,
        cuda_arch=cuda_arch,
        source_ref=source_ref,
        expected_archive_sha=published_archive_sha,
        verify=verify,
    )
    if cached is not None:
        os.environ["MMM_LLAMA_SERVER_DISTRIBUTION"] = "prebuilt-cache"
        return str(cached)

    with tempfile.TemporaryDirectory(
        prefix="native-llama-",
        dir=cache_parent,
    ) as temporary:
        temp = Path(temporary)
        archive = temp / _asset_name(cuda_arch, source_ref=source_ref)
        checksum = temp / (archive.name + ".sha256")
        expected_archive_sha = published_archive_sha
        if expected_archive_sha is None:
            try:
                expected_archive_sha = _read_expected_sha256(url, checksum)
            except urllib.error.HTTPError as exc:
                if exc.code == 404 and not custom_url:
                    # The GitLab CI job has not published this architecture
                    # yet. A missing asset is not a checksum or ABI failure.
                    print("native llama-server: GitLab package not yet published",
                          f"SM{cuda_arch}", flush=True)
                    return None
                raise
        _download(url, archive)
        actual_archive_sha = _sha256(archive)
        if actual_archive_sha != expected_archive_sha:
            raise RuntimeError(
                "prebuilt native llama archive checksum mismatch: "
                f"expected {expected_archive_sha}, found {actual_archive_sha}"
            )
        extracted = temp / "extracted"
        _safe_extract(archive, extracted)
        binary = _validate_bundle(
            extracted,
            cuda_arch=cuda_arch,
            source_ref=source_ref,
        )
        _prepend_library_path(binary.parent)
        _verify_linkage(binary)
        ok, detail = verify(binary)
        if not ok:
            raise RuntimeError(
                "prebuilt native llama verification failed: " + detail
            )

        relative_binary = binary.relative_to(extracted.resolve())
        if install_dir.exists():
            shutil.rmtree(install_dir)
        os.replace(extracted, install_dir)
        _write_cache_receipt(install_dir, expected_archive_sha)

    final_binary = (install_dir / relative_binary).resolve()
    if not final_binary.is_file():
        raise RuntimeError("installed prebuilt native llama-server disappeared after rename")
    _prepend_library_path(final_binary.parent)
    os.environ["MMM_LLAMA_SERVER_DISTRIBUTION"] = "prebuilt-download"
    return str(final_binary)


__all__ = [
    "BUNDLE_RELEASE_TAG",
    "BUNDLE_SCHEMA_VERSION",
    "SUPPORTED_CUDA_ARCHES",
    "ensure_prebuilt_native_server",
]
