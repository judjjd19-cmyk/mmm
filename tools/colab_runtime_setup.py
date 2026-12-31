from __future__ import annotations

import hashlib
import importlib
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version
from pathlib import Path
from typing import Any
from packaging.version import InvalidVersion, Version
from urllib.parse import urlsplit, urlunsplit

SETUP_API_VERSION = "mmm/colab-runtime-setup-v4-max-native"
RECEIPT_SCHEMA_VERSION = "mmm/colab-setup-receipt-v2"
REMOTE_PROFILE = "remote_quality"
REMOTE_TEXT_ROLES = ("PLANNER", "RESEARCH", "CODER", "CODER_SAFE", "VISION")
_REMOTE_PROFILE_ENV_NAMES = tuple(
    name
    for role in REMOTE_TEXT_ROLES
    for name in (
        f"MMM_{role}_BASE_URL",
        f"MMM_{role}_MODEL",
        f"MMM_{role}_API_KEY",
    )
) + (
    "MMM_IMAGE_BASE_URL",
    "MMM_IMAGE_MODEL",
    "MMM_IMAGE_API_KEY",
    "MMM_SPEECH_BASE_URL",
    "MMM_SPEECH_MODEL",
    "MMM_SPEECH_API_KEY",
)
_LOCAL_PROFILE_ENV_NAMES = (
    "LLAMA_SERVER_URL",
    "MMM_LLAMA_SERVER_BIN",
    "MMM_LLAMA_SERVER_DISTRIBUTION",
    "MMM_LLAMA_SERVER_SOURCE_DIR",
)
REMOTE_PROJECT_INSTALL_TARGET = ".[ui,rag,speech,production-audio]"
LOCAL_PROJECT_INSTALL_TARGET = ".[ui,local-model,rag,speech,production-audio]"
# A pip network timeout is not an overall resolver deadline. Keep both
# bounded so a Colab setup cell cannot spend hours backtracking.
_PROJECT_PIP_INSTALL_DEADLINE_SECONDS = 240
_PROJECT_PIP_NETWORK_TIMEOUT_SECONDS = 25
_PROJECT_PIP_NETWORK_RETRIES = 2

# Pinned official ggml-org/llama.cpp release commit. Local GGUF execution uses the
# native llama-server binary from the verified prebuilt bundle. Source compilation is
# emergency-only and must be explicitly enabled; there is no Python binding fallback.
LLAMA_SERVER_SOURCE_REPOSITORY = "https://github.com/ggml-org/llama.cpp.git"
LLAMA_SERVER_SOURCE_REF = "1579b02545274244eb159d204218d8dfab37baf0"
LLAMA_SERVER_DEFAULT_SOURCE_DIR = Path("/content/llama.cpp")
_NATIVE_VERIFY_CACHE: dict[tuple[object, ...], tuple[bool, str]] = {}
_NATIVE_VERIFY_CACHE_LIMIT = 16


def _native_source_ref(profile: object) -> str:
    # This setup script can be loaded before project installation; import is
    # deferred until the profile is selected.
    from minecraft_mod_ai.muse_runtime_contract import MUSE_LLAMA_SOURCE_REF, MUSE_PROFILES
    return MUSE_LLAMA_SOURCE_REF if str(profile).strip() in MUSE_PROFILES else LLAMA_SERVER_SOURCE_REF


def _is_local_profile(profile: object) -> bool:
    return str(profile or "").strip() != REMOTE_PROFILE


def _clear_inactive_profile_environment(*, local_profile: bool) -> None:
    """Remove state owned by the profile that is no longer active."""

    stale_names = _REMOTE_PROFILE_ENV_NAMES if local_profile else _LOCAL_PROFILE_ENV_NAMES
    for name in stale_names:
        os.environ.pop(name, None)


def _env_enabled(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off"}


def _canonical_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(
        payload,
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    )


def _safe_remote_url(value: str) -> str:
    parsed = urlsplit(value.strip())
    if not parsed.scheme or not parsed.hostname:
        return ""
    try:
        port = parsed.port
    except ValueError:
        return ""
    host = parsed.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if port is not None:
        host = f"{host}:{port}"
    return urlunsplit((parsed.scheme, host, parsed.path.rstrip("/"), "", ""))


def _validated_remote_url(value: str) -> str:
    endpoint = value.strip()
    try:
        parsed = urlsplit(endpoint)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("remote_quality requires a valid HTTPS API base URL.") from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise ValueError(
            "remote_quality requires an HTTPS API base URL without embedded "
            "credentials, query parameters, or fragments."
        )
    return endpoint


def setup_request_fingerprint(
    *,
    repo_dir: str | Path,
    used_commit: str,
    model_profile: str,
    save_to_google_drive: bool,
    remote_base_url: str = "",
    remote_text_model: str = "",
    remote_image_model: str = "",
    remote_speech_model: str = "",
) -> str:
    local_profile = _is_local_profile(model_profile)
    request = {
        "setup_api_version": SETUP_API_VERSION,
        "repo_dir": str(Path(repo_dir).resolve()),
        "used_commit": used_commit.strip(),
        "model_profile": model_profile.strip(),
        "save_to_google_drive": bool(save_to_google_drive),
        "remote_base_url": "" if local_profile else remote_base_url.strip(),
        "remote_text_model": "" if local_profile else remote_text_model.strip(),
        "remote_image_model": "" if local_profile else remote_image_model.strip(),
        "remote_speech_model": "" if local_profile else remote_speech_model.strip(),
        "llama_server_source_ref": _native_source_ref(model_profile) if local_profile else "",
    }
    return hashlib.sha256(_canonical_json(request).encode("utf-8")).hexdigest()


def _git_head(repo_dir: Path) -> str:
    return subprocess.check_output(
        ["git", "-C", str(repo_dir), "rev-parse", "HEAD"],
        text=True,
    ).strip()


def _tracked_changes(repo_dir: Path) -> str:
    return subprocess.check_output(
        [
            "git",
            "-C",
            str(repo_dir),
            "status",
            "--porcelain",
            "--untracked-files=no",
        ],
        text=True,
    ).strip()


def _file_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _installed_version(distribution: str) -> str | None:
    try:
        return package_version(distribution)
    except PackageNotFoundError:
        return None


def _shutdown_loaded_managed_llama_server() -> bool:
    """Stop the old managed native server before purging a hot Colab engine.

    A source update can change server launch flags. Keeping the previous process alive
    while replacing its Python owner leaves LLAMA_SERVER_URL pointing at a server with
    stale capabilities and loses the process handle needed for a clean restart.
    """

    module = sys.modules.get("minecraft_mod_ai.llama_server_autotune")
    if module is None:
        return False
    shutdown = getattr(module, "_shutdown_managed_server", None)
    if not callable(shutdown):
        return False
    managed_url = str(getattr(module, "_MANAGED_URL", "") or "").strip()
    try:
        shutdown()
    except Exception as exc:
        raise RuntimeError(
            "Failed to stop the managed llama-server before engine reload. "
            "Restart the Colab runtime and rerun setup cell 2."
        ) from exc
    if managed_url and os.environ.get("LLAMA_SERVER_URL", "").strip() == managed_url:
        os.environ.pop("LLAMA_SERVER_URL", None)
    return True


def _reset_inactive_profile_state(*, local_profile: bool) -> None:
    """Quiesce runtime state owned by the profile being left."""

    if not local_profile:
        _shutdown_loaded_managed_llama_server()
    _clear_inactive_profile_environment(local_profile=local_profile)


def _validate_checkout(
    *,
    repo_dir: Path,
    used_commit: str,
    previous_commit: str,
    engine_was_loaded: bool,
    engine_module_file: str,
) -> None:
    del engine_module_file
    if not (repo_dir / ".git").is_dir():
        raise RuntimeError(f"Not a Git checkout: {repo_dir}")
    actual_commit = _git_head(repo_dir)
    if actual_commit != used_commit:
        raise RuntimeError(
            "The pulled checkout changed before setup started: "
            f"expected {used_commit}, found {actual_commit}."
        )
    if _tracked_changes(repo_dir):
        raise RuntimeError(
            "The pulled checkout contains tracked local changes. Remove the "
            "Colab checkout and rerun setup cell 2."
        )
    if engine_was_loaded:
        if not previous_commit or previous_commit.strip() != used_commit:
            print(
                f"engine reload: {previous_commit[:7] if previous_commit else 'old'} -> "
                f"{used_commit[:7]}",
                flush=True,
            )
        else:
            print(
                "engine reload: stopping the previous managed runtime before "
                "reapplying notebook settings",
                flush=True,
            )
        _shutdown_loaded_managed_llama_server()
        previous_watchdog = sys.modules.get("minecraft_mod_ai.runtime_memory_watchdog")
        if previous_watchdog is not None:
            stop_watchdog = getattr(previous_watchdog, "shutdown_kernel_memory_watchdog", None)
            if callable(stop_watchdog):
                stop_watchdog()
        for name in list(sys.modules):
            if name == "minecraft_mod_ai" or name.startswith("minecraft_mod_ai."):
                sys.modules.pop(name, None)
        importlib.invalidate_caches()


def _require_local_cuda() -> Any:
    try:
        import torch
    except ImportError as exc:
        raise RuntimeError(
            "PyTorch is not installed. Select a Colab GPU runtime."
        ) from exc
    if not torch.cuda.is_available():
        raise RuntimeError(
            "The selected local profile requires a Colab GPU runtime; CUDA is unavailable."
        )
    return torch


def _cuda_runtime_library_dirs(torch: Any) -> tuple[Path, ...]:
    """Discover CUDA runtime shared-library directories used by the active PyTorch."""

    candidates: list[Path] = []
    torch_file = str(getattr(torch, "__file__", "") or "").strip()
    if torch_file:
        candidates.append(Path(torch_file).expanduser().resolve().parent / "lib")

    for package in (
        "nvidia.cuda_runtime",
        "nvidia.cublas",
        "nvidia.cuda_nvrtc",
        "nvidia.nvjitlink",
        "nvidia.cusparse",
        "nvidia.cusolver",
    ):
        try:
            spec = importlib.util.find_spec(package)
        except (ImportError, ModuleNotFoundError, ValueError):
            spec = None
        if spec is None:
            continue
        locations = list(spec.submodule_search_locations or ())
        if not locations and spec.origin:
            locations = [str(Path(spec.origin).resolve().parent)]
        for location in locations:
            candidates.append(Path(location).expanduser().resolve() / "lib")

    for variable in ("CUDA_HOME", "CUDA_PATH", "CUDA_ROOT"):
        raw = os.environ.get(variable, "").strip()
        if raw:
            candidates.append(Path(raw).expanduser().resolve() / "lib64")
    candidates.extend(
        (
            Path("/usr/local/cuda/lib64"),
            Path("/usr/local/cuda-12/lib64"),
            Path("/usr/local/cuda-12.4/lib64"),
        )
    )

    found: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        try:
            resolved = candidate.resolve(strict=False)
        except OSError:
            continue
        key = str(resolved)
        if key in seen or not resolved.is_dir():
            continue
        seen.add(key)
        found.append(resolved)
    return tuple(found)


def _activate_cuda_runtime_library_path(torch: Any) -> tuple[Path, ...]:
    """Expose PyTorch's CUDA wheel libraries to native llama subprocesses."""

    directories = _cuda_runtime_library_dirs(torch)
    current = [
        part for part in os.environ.get("LD_LIBRARY_PATH", "").split(os.pathsep) if part
    ]
    ordered = [str(path) for path in directories]
    for value in current:
        if value not in ordered:
            ordered.append(value)
    if ordered:
        os.environ["LD_LIBRARY_PATH"] = os.pathsep.join(ordered)
    return directories


def _native_source_dir() -> Path:
    raw = os.environ.get("MMM_LLAMA_SERVER_SOURCE_DIR", "").strip()
    return (
        Path(raw).expanduser().resolve()
        if raw
        else LLAMA_SERVER_DEFAULT_SOURCE_DIR.resolve()
    )


def _native_server_candidates() -> list[Path]:
    values: list[Path] = []
    explicit = os.environ.get("MMM_LLAMA_SERVER_BIN", "").strip()
    if explicit:
        values.append(Path(explicit).expanduser())
    discovered = shutil.which("llama-server")
    if discovered:
        values.append(Path(discovered))
    source = _native_source_dir()
    values.append(source / "build" / "bin" / "llama-server")
    values.append(
        Path.home()
        / ".cache"
        / "mmm"
        / "llama.cpp"
        / "build"
        / "bin"
        / "llama-server"
    )

    unique: list[Path] = []
    seen: set[str] = set()
    for value in values:
        try:
            key = str(value.expanduser().resolve(strict=False))
        except OSError:
            key = str(value.expanduser().absolute())
        if key in seen:
            continue
        seen.add(key)
        unique.append(value)
    return unique


def _native_cuda_backend(binary: Path) -> Path | None:
    roots = [binary.parent, binary.parent.parent]
    for root in roots:
        for pattern in ("libggml-cuda.so", "libggml-cuda.so.*"):
            matches = sorted(path for path in root.rglob(pattern) if path.is_file())
            if matches:
                return matches[0]
    return None


def _native_verify_signature(binary: Path, backend: Path) -> tuple[object, ...]:
    binary = binary.resolve()
    backend = backend.resolve()
    binary_stat = binary.stat()
    backend_stat = backend.stat()
    return (
        str(binary),
        int(binary_stat.st_size),
        int(binary_stat.st_mtime_ns),
        str(backend),
        int(backend_stat.st_size),
        int(backend_stat.st_mtime_ns),
        os.environ.get("LD_LIBRARY_PATH", ""),
    )


def _verify_native_server(binary: Path, *, source_ref: str = LLAMA_SERVER_SOURCE_REF) -> tuple[bool, str]:
    if not binary.is_file() or not os.access(binary, os.X_OK):
        return False, "binary missing or not executable"
    backend = _native_cuda_backend(binary)
    if backend is None:
        return False, "CUDA backend library is missing"
    try:
        signature = (*_native_verify_signature(binary, backend), source_ref)
    except OSError as exc:
        return False, f"native server stat failed: {type(exc).__name__}: {exc}"
    cached = _NATIVE_VERIFY_CACHE.get(signature)
    if cached is not None:
        return cached
    try:
        completed = subprocess.run(
            [str(binary), "--version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            check=False,
            timeout=20,
        )
    except Exception as exc:
        return False, f"version probe failed: {type(exc).__name__}: {exc}"
    if completed.returncode != 0:
        return False, "version probe failed: " + completed.stdout[-1000:]
    from minecraft_mod_ai.llama_server_version_contract import pinned_server_commit

    commit = pinned_server_commit(completed.stdout, source_ref)
    if not commit:
        return False, (
            f"native llama-server requires pinned source {source_ref[:7]}; "
            f"reported {completed.stdout.strip()[:250]!r}"
        )
    result = (True, f"binary={binary.name} cuda_backend={backend.name} source=pinned-commit:{commit}")
    _NATIVE_VERIFY_CACHE[signature] = result
    while len(_NATIVE_VERIFY_CACHE) > _NATIVE_VERIFY_CACHE_LIMIT:
        _NATIVE_VERIFY_CACHE.pop(next(iter(_NATIVE_VERIFY_CACHE)))
    return result


def _find_verified_native_server() -> Path | None:
    for candidate in _native_server_candidates():
        ok, _detail = _verify_native_server(candidate)
        if ok:
            return candidate.resolve()
    return None


def _load_native_bundle_module() -> Any:
    name = "_mmm_native_llama_bundle"
    cached = sys.modules.get(name)
    if cached is not None:
        return cached
    path = Path(__file__).resolve().with_name("native_llama_bundle.py")
    if not path.is_file() or path.is_symlink():
        raise RuntimeError(f"native llama bundle loader is unavailable: {path}")
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load native llama bundle loader: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


def _ensure_prebuilt_native_server(*, cuda_arch: str, source_ref: str = LLAMA_SERVER_SOURCE_REF) -> str | None:
    from minecraft_mod_ai.muse_runtime_contract import MUSE_LLAMA_SOURCE_REF
    if source_ref == MUSE_LLAMA_SOURCE_REF:
        if not _env_enabled("MMM_LLAMA_PREBUILT", True):
            return None
        # GitLab CI native packages remain available as a deliberate alternate;
        # the Muse default uses the official immutable upstream binary while
        # the project CI quota prevents building its own package.
        distribution = os.environ.get("MMM_MUSE_NATIVE_DISTRIBUTION", "official")
        if distribution == "official":
            path = Path(__file__).resolve().with_name("muse_official_release.py")
            spec = importlib.util.spec_from_file_location("_mmm_muse_official_release", path)
            if spec is None or spec.loader is None:
                raise RuntimeError("official Muse runtime installer unavailable")
            official = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(official)
            return official.ensure_official_muse_server(
                cuda_arch=cuda_arch, source_ref=source_ref,
                verify=lambda binary: _verify_native_server(binary, source_ref=source_ref))
        if distribution != "gitlab":
            raise RuntimeError("unsupported Muse native distribution")
    module = _load_native_bundle_module()
    ensure = getattr(module, "ensure_prebuilt_native_server", None)
    if not callable(ensure):
        raise RuntimeError("native llama bundle loader has no installer entry point")
    return ensure(
        cuda_arch=cuda_arch,
        source_ref=source_ref,
        verify=_verify_native_server if source_ref == LLAMA_SERVER_SOURCE_REF else lambda path: _verify_native_server(path, source_ref=source_ref),
    )


def _run_logged(command: list[str], *, cwd: Path | None = None) -> None:
    process = subprocess.Popen(
        command,
        cwd=str(cwd) if cwd is not None else None,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    if process.stdout is not None:
        for line in process.stdout:
            print(line, end="", flush=True)
    returncode = process.wait()
    if returncode != 0:
        raise subprocess.CalledProcessError(returncode, command)


def _prepare_native_source(source_dir: Path) -> None:
    source_dir.parent.mkdir(parents=True, exist_ok=True)
    if not (source_dir / ".git").is_dir():
        if source_dir.exists():
            raise RuntimeError(
                f"native source directory already exists but is not a Git checkout: "
                f"{source_dir}. Refusing to delete unrelated user data."
            )
        source_dir.parent.mkdir(parents=True, exist_ok=True)
        print("native llama-server: initializing pinned shallow source checkout", flush=True)
        _run_logged(["git", "init", str(source_dir)])
        _run_logged(["git", "-C", str(source_dir), "remote", "add",
                     "origin", LLAMA_SERVER_SOURCE_REPOSITORY])
    current = ""
    try:
        current = _git_head(source_dir)
    except Exception:
        pass
    if current != LLAMA_SERVER_SOURCE_REF:
        print(
            "native llama-server: selecting pinned commit",
            LLAMA_SERVER_SOURCE_REF[:12],
            flush=True,
        )
        _run_logged(
            [
                "git",
                "-C",
                str(source_dir),
                "fetch",
                "--depth",
                "1",
                "origin",
                LLAMA_SERVER_SOURCE_REF,
            ]
        )
        _run_logged(
            [
                "git",
                "-C",
                str(source_dir),
                "checkout",
                "--detach",
                "FETCH_HEAD",
            ]
        )
    if _git_head(source_dir) != LLAMA_SERVER_SOURCE_REF:
        raise RuntimeError("native llama-server source commit verification failed")



def _ensure_native_server(torch: Any, *, source_ref: str = LLAMA_SERVER_SOURCE_REF) -> str:
    """Require a verified GitLab CI CUDA build; never build or read Drive cache."""
    _activate_cuda_runtime_library_path(torch)
    major, minor = torch.cuda.get_device_capability(0)
    cuda_arch = str(int(major) * 10 + int(minor))
    prebuilt = (_ensure_prebuilt_native_server(cuda_arch=cuda_arch) if source_ref == LLAMA_SERVER_SOURCE_REF else _ensure_prebuilt_native_server(cuda_arch=cuda_arch, source_ref=source_ref))
    if prebuilt is None:
        raise RuntimeError(
            f"GITLAB_CI_NATIVE_PACKAGE_UNPUBLISHED: CUDA SM{cuda_arch} has "
            "no matching GitLab CI-built llama-server package. "
            "Complete GitLab CI identity verification and run the manual "
            "bake_native_llama_cuda job for the GPU architecture; then rerun "
            "this Colab setup cell. No Google Drive cache or Colab source "
            "compilation will be used."
        )
    resolved = str(Path(prebuilt).expanduser().resolve())
    ok, detail = (_verify_native_server(Path(resolved)) if source_ref == LLAMA_SERVER_SOURCE_REF else _verify_native_server(Path(resolved), source_ref=source_ref))
    if not ok:
        raise RuntimeError(
            "GITLAB_CI_NATIVE_VERIFICATION_FAILED: " + detail
        )
    os.environ["MMM_LLAMA_SERVER_BIN"] = resolved
    print("native llama-server: using verified package", os.environ.get("MMM_LLAMA_SERVER_DISTRIBUTION", "GitLab CI"), resolved, flush=True)
    return resolved


def _native_numpy_constraints() -> tuple[str, str, str]:
    """Preserve Colab's installed NumPy wheel; select a compatible Numba ABI.

    NumPy 2.4+ needs Numba >=0.64, whereas the historical Numba 0.61
    pin only accepts NumPy <2.3. Reading package metadata does not import
    any native extension into the active notebook kernel.
    """
    installed = _installed_version("numpy")
    if not installed:
        return ("numpy==2.1.3", "numba==0.61.2", "llvmlite==0.44.0")
    try:
        numpy_version = Version(installed)
    except InvalidVersion as exc:
        raise RuntimeError(
            "COLAB_UNSUPPORTED_NUMPY_BASELINE: invalid installed NumPy version " + installed
        ) from exc
    if not (Version("1.26") <= numpy_version < Version("2.6")):
        raise RuntimeError(
            "COLAB_UNSUPPORTED_NUMPY_BASELINE: existing NumPy " + installed
            + " cannot be retained under M.M.M's supported dependency matrix. "
            "Choose a compatible Colab runtime rather than silently replacing "
            "an already-loaded native extension."
        )
    if numpy_version >= Version("2.3"):
        # Numba 0.68.1 supports NumPy 2.0..<2.6, Python 3.10..<3.16.
        return (f"numpy=={installed}", "numba==0.68.1", "llvmlite==0.50.0")
    # Numba 0.61.2 supports NumPy 1.24..<1.27 and 2.0..<2.3.
    return (f"numpy=={installed}", "numba==0.61.2", "llvmlite==0.44.0")


def _runtime_pip_constraints() -> Path:
    """Atomically materialize Colab-specific pins without mutating the repo."""
    static = Path(__file__).with_name("colab_pip_constraints.txt")
    text = static.read_text(encoding="utf-8")
    pinned = _native_numpy_constraints()
    cache = (Path.home() / ".cache" / "mmm" / "pip-constraints").resolve()
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / "colab_pip_constraints.txt"
    contents = (
        "# Generated for this kernel's installed NumPy (no forced NumPy replacement).\n"
        + "\n".join(pinned) + "\n\n" + text
    )
    if target.is_file() and target.read_text(encoding="utf-8") == contents:
        return target
    temp = target.with_suffix(".tmp")
    temp.write_text(contents, encoding="utf-8")
    os.replace(temp, target)
    return target


def _project_install_receipt_path() -> Path:
    return (Path.home() / ".cache" / "mmm" / "project-install-receipt.json").resolve()


def _project_install_fingerprint(target: str) -> str:
    repo_root = Path(__file__).resolve().parents[1]
    pyproject = repo_root / "pyproject.toml"
    constraints = repo_root / "tools" / "colab_pip_constraints.txt"
    payload = {
        "schema": "mmm/project-install-receipt-v1",
        "repo_root": str(repo_root),
        "python_executable": str(Path(sys.executable).resolve()),
        "python_version": sys.version,
        "target": target,
        "pyproject_sha256": _file_sha256(pyproject),
        "colab_constraints_sha256": _file_sha256(constraints),
        "native_numpy_constraints": _native_numpy_constraints(),
    }
    return hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()


def _core_stack_preflight() -> tuple[bool, str]:
    """Check only required core production dependencies, not FLUX/rembg."""
    code = (
        "import yaml, httpx, jsonschema, anyio, lark, markdown_it, json_repair, packaging\n"
        "import tree_sitter, tree_sitter_java\n"
        "from importlib.metadata import distributions\n"
        "installed = {d.metadata.get('Name', '').casefold() for d in distributions()}\n"
        "if 'numpy' in installed: import numpy\n"
        "if 'numba' in installed: import numba\n"
        "if 'pillow' in installed:\n"
        "    from io import BytesIO\n    from PIL import Image\n    buffer = BytesIO()\n"
        "    Image.new('RGBA', (2, 2), (17, 31, 47, 128)).save(buffer, format='PNG')\n"
        "    buffer.seek(0)\n    with Image.open(buffer) as image:\n"
        "        image.load()\n"
        "        if image.mode != 'RGBA' or image.getpixel((0, 0)) != (17, 31, 47, 128):\n"
        "            raise RuntimeError('Pillow RGBA PNG native round-trip failed')\n"
        "print('M.M.M core production imports=OK')\n"
    )
    try:
        result = subprocess.run(
            [sys.executable, "-c", code],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, check=False, timeout=45,
        )
    except subprocess.TimeoutExpired:
        return False, "Core production dependency import timed out."
    output = result.stdout.strip()
    if result.returncode:
        return False, output[-8000:]
    return True, output


def _save_project_install_receipt(path: Path, fingerprint: str, target: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        _canonical_json({
            "schema_version": "mmm/project-install-receipt-v1",
            "fingerprint": fingerprint,
            "target": target,
        }) + "\n",
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _install_project(*, local_profile: bool) -> None:
    target = LOCAL_PROJECT_INSTALL_TARGET if local_profile else REMOTE_PROJECT_INSTALL_TARGET
    fingerprint = _project_install_fingerprint(target)
    constraints = _runtime_pip_constraints()
    receipt_path = _project_install_receipt_path()
    # Keep track of native Python extensions already loaded into this kernel.
    # Replacing any of their wheel files cannot refresh those live extensions.
    native_distributions = {
        "numpy": "numpy",
        "numba": "numba",
        "llvmlite": "llvmlite",
        "PIL": "Pillow",
        "scipy": "scipy",
        "sklearn": "scikit-learn",
    }
    loaded_native_versions = {
        dist: getattr(sys.modules[mod], "__version__", None)
        for mod, dist in native_distributions.items()
        if mod in sys.modules
    }
    disk_native_versions_before = {
        dist: _installed_version(dist) for dist in native_distributions.values()
    }
    # A prior installation may have changed the NumPy wheel without a kernel
    # restart. Re-running pip in that already-inconsistent process cannot repair
    # its loaded native modules, and needlessly re-resolves every dependency.
    mismatched_loaded = [
        dist for dist, loaded_version in loaded_native_versions.items()
        if loaded_version and disk_native_versions_before[dist]
        and loaded_version != disk_native_versions_before[dist]
    ]
    if mismatched_loaded:
        raise RuntimeError(
            "COLAB_NATIVE_EXTENSION_MISMATCH: installed packages and the live "
            "Colab kernel differ (" + ", ".join(sorted(mismatched_loaded)) + "). "
            "Select Runtime > Restart session ONCE, then rerun the notebook "
            "from cell 1. Do not rerun pip in the current kernel."
        )
    try:
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except Exception:
        receipt = {}
    # NumPy may already be imported by a previously executed Colab cell.
    # Never silently replace a loaded compiled NumPy extension in that process.
    if (
        receipt.get("schema_version") == "mmm/project-install-receipt-v1"
        and receipt.get("fingerprint") == fingerprint
        and _installed_version("mmm-make-mincraft-mode") is not None
    ):
        healthy, detail = _core_stack_preflight()
        if healthy and all(
            not loaded_version or loaded_version == _installed_version(dist)
            for dist, loaded_version in loaded_native_versions.items()
        ):
            print("project dependencies: receipt and core imports verified; pip skipped", flush=True)
            return
        print("project dependencies: stale receipt; core imports failed:", detail[-1500:], flush=True)

    print(
        "project dependencies: installing",
        target,
        f"deadline={_PROJECT_PIP_INSTALL_DEADLINE_SECONDS}s",
        flush=True,
    )
    # GNU timeout applies to the whole pip process, including dependency
    # backtracking and downloads; pip's own --timeout covers only socket I/O.
    # No whole-install retry: that would repeat the same expensive resolution.
    timeout_binary = shutil.which("timeout")
    if not timeout_binary:
        raise RuntimeError(
            "COLAB_PIP_DEADLINE_UNAVAILABLE: GNU timeout is required by the "
            "Colab installation contract; refusing an unbounded pip install."
        )
    command = [
        timeout_binary,
        "--signal=TERM",
        "--kill-after=10s",
        f"{_PROJECT_PIP_INSTALL_DEADLINE_SECONDS}s",
        sys.executable,
        "-m",
        "pip",
        "install",
        "--prefer-binary",
        "--no-build-isolation",
        "--disable-pip-version-check",
        "--timeout",
        str(_PROJECT_PIP_NETWORK_TIMEOUT_SECONDS),
        "--retries",
        str(_PROJECT_PIP_NETWORK_RETRIES),
        "--constraint",
        str(constraints),
        "-e",
        target,
    ]
    try:
        _run_logged(command)
    except subprocess.CalledProcessError as exc:
        if exc.returncode in (124, 137):
            raise RuntimeError(
                "COLAB_PIP_INSTALL_DEADLINE_EXCEEDED: editable dependency "
                f"install exceeded {_PROJECT_PIP_INSTALL_DEADLINE_SECONDS}s. "
                "Stopped resolver/download instead of waiting indefinitely. "
                "Inspect pip's last output for package conflicts, and update "
                "tools/colab_pip_constraints.txt as one compatible set."
            ) from exc
        raise RuntimeError(
            "COLAB_PIP_INSTALL_FAILED: pinned Colab dependencies did not "
            f"install (exit={exc.returncode}); see pip output above. "
            "Do not silently bypass the pinned core dependency contracts."
        ) from exc

    healthy, detail = _core_stack_preflight()
    repaired_numpy = False
    if not healthy and "_blas_supports_fpe" in detail:
        # The exact observed Colab failure is an inconsistent NumPy binary /
        # Python import state. Reinstall the compatible wheel, not a monkeypatch
        # of NumPy's private compiled symbols.
        print("project dependencies: repairing NumPy _blas_supports_fpe import failure", flush=True)
        current_numpy = _installed_version("numpy")
        if current_numpy is None:
            raise RuntimeError("NumPy installation is missing; native extension unavailable.")
        _run_logged([
            sys.executable, "-m", "pip", "install",
            "--disable-pip-version-check", "--prefer-binary",
            "--only-binary=:all:", "--force-reinstall", "--no-deps",
            "--constraint", str(constraints),
            "numpy==" + current_numpy,
        ])
        repaired_numpy = True
        healthy, detail = _core_stack_preflight()
    if not healthy:
        raise RuntimeError(
            "Core production dependency imports remain broken after installation. "
            "Fix the reported Python packages before running production. "
            f"Original import traceback:\\n{detail}"
        )
    modified_loaded_native = [
        dist
        for dist, loaded_version in loaded_native_versions.items()
        if (
            disk_native_versions_before[dist] != _installed_version(dist)
            or (loaded_version and loaded_version != _installed_version(dist))
        )
    ]
    if repaired_numpy and "numpy" in loaded_native_versions:
        modified_loaded_native.append("numpy")
    # Successful disk installation must be recorded before a necessary native
    # kernel restart; otherwise re-running the notebook reinstalls everything.
    _save_project_install_receipt(receipt_path, fingerprint, target)
    if modified_loaded_native:
        print(
            "COLAB_RESTART_REQUIRED: installed packages are ready, but this "
            "kernel still owns older native extensions: "
            + ", ".join(sorted(set(modified_loaded_native))),
            flush=True,
        )
        raise RuntimeError(
            "Colab binary dependency changes require one kernel restart. "
            "Select Runtime > Restart session, then rerun the notebook from "
            "cell 1. The pinned NumPy/Numba constraints prevent repeated "
            "upgrades on subsequent setup runs."
        )
    print("project dependencies: core imports verified:", detail, flush=True)
    print("project dependencies: installed", flush=True)


def _preflight_jdtls() -> str:
    from minecraft_mod_ai.jdtls_bootstrap import ensure_jdtls

    print("JDT LS: checking", flush=True)
    launcher = ensure_jdtls().resolve()
    if not launcher.is_file() or not os.access(launcher, os.X_OK):
        raise RuntimeError(f"Managed JDT LS launcher is unavailable: {launcher}")
    resolved = str(launcher)
    os.environ["MMM_JDTLS_CMD"] = resolved
    print("JDT LS: available", resolved, flush=True)
    return resolved


def _configure_output(save_to_google_drive: bool) -> str:
    if save_to_google_drive:
        try:
            from google.colab import drive
        except ImportError as exc:
            raise RuntimeError(
                "Google Drive output was requested outside Google Colab."
            ) from exc
        drive.mount("/content/drive")
        return "/content/drive/MyDrive/M.M.M-output"
    return "/content/mmm-output"


def _configure_remote(
    *,
    remote_base_url: str,
    remote_text_model: str,
    remote_image_model: str,
    remote_speech_model: str,
) -> None:
    from getpass import getpass

    endpoint = _validated_remote_url(remote_base_url)
    text_model = remote_text_model.strip()
    if not text_model:
        raise ValueError("remote_quality requires a text model name.")
    remote_key = getpass("Remote model API key: ").strip()
    if not remote_key:
        raise ValueError("The remote model API key is empty.")
    for role in REMOTE_TEXT_ROLES:
        os.environ[f"MMM_{role}_BASE_URL"] = endpoint
        os.environ[f"MMM_{role}_MODEL"] = text_model
        os.environ[f"MMM_{role}_API_KEY"] = remote_key
    os.environ["MMM_IMAGE_BASE_URL"] = endpoint
    os.environ["MMM_IMAGE_MODEL"] = remote_image_model.strip() or text_model
    os.environ["MMM_IMAGE_API_KEY"] = remote_key
    os.environ["MMM_SPEECH_BASE_URL"] = endpoint
    os.environ["MMM_SPEECH_MODEL"] = remote_speech_model.strip() or text_model
    os.environ["MMM_SPEECH_API_KEY"] = remote_key


def _assert_remote_environment(
    *,
    remote_base_url: str,
    remote_text_model: str,
    remote_image_model: str,
    remote_speech_model: str,
) -> None:
    endpoint = _validated_remote_url(remote_base_url)
    text_model = remote_text_model.strip()
    expected: dict[str, str] = {}
    for role in REMOTE_TEXT_ROLES:
        expected[f"MMM_{role}_BASE_URL"] = endpoint
        expected[f"MMM_{role}_MODEL"] = text_model
    expected.update(
        {
            "MMM_IMAGE_BASE_URL": endpoint,
            "MMM_IMAGE_MODEL": remote_image_model.strip() or text_model,
            "MMM_SPEECH_BASE_URL": endpoint,
            "MMM_SPEECH_MODEL": remote_speech_model.strip() or text_model,
        }
    )
    mismatched = [name for name, value in expected.items() if os.environ.get(name) != value]
    key_names = [
        *(f"MMM_{role}_API_KEY" for role in REMOTE_TEXT_ROLES),
        "MMM_IMAGE_API_KEY",
        "MMM_SPEECH_API_KEY",
    ]
    missing_keys = [name for name in key_names if not os.environ.get(name)]
    if mismatched or missing_keys:
        raise RuntimeError(
            "Remote model environment changed after setup. Rerun setup cell 2 before "
            "planning or building."
        )


def _runtime_details(torch: Any | None) -> dict[str, Any]:
    details: dict[str, Any] = {
        "python": sys.version.split()[0],
        "cuda_available": bool(torch is not None and torch.cuda.is_available()),
        "cpu_count": int(os.cpu_count() or 1),
    }
    try:
        memory: dict[str, int] = {}
        for raw_line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            key, separator, raw_value = raw_line.partition(":")
            if not separator:
                continue
            fields = raw_value.strip().split()
            if not fields:
                continue
            memory[key] = int(fields[0]) * 1024
        if memory.get("MemTotal", 0) > 0:
            details["system_ram_total_bytes"] = memory["MemTotal"]
            details["system_ram_available_bytes"] = memory.get(
                "MemAvailable",
                memory.get("MemFree", 0),
            )
    except (OSError, ValueError):
        pass
    if details["cuda_available"]:
        free_bytes, total_bytes = torch.cuda.mem_get_info()
        details.update(
            {
                "gpu": torch.cuda.get_device_name(0),
                "compute_capability": ".".join(
                    str(part) for part in torch.cuda.get_device_capability(0)
                ),
                "vram_free_bytes": int(free_bytes),
                "vram_total_bytes": int(total_bytes),
            }
        )
    return details


def _build_receipt(
    *,
    repo_dir: Path,
    used_commit: str,
    model_profile: str,
    save_to_google_drive: bool,
    output_root: str,
    remote_base_url: str,
    remote_text_model: str,
    remote_image_model: str,
    remote_speech_model: str,
    setup_fingerprint: str,
    torch: Any | None,
    llama_server_binary: str,
) -> dict[str, Any]:
    script_path = Path(__file__).resolve()
    local_profile = _is_local_profile(model_profile)
    return {
        "schema_version": RECEIPT_SCHEMA_VERSION,
        "setup_api_version": SETUP_API_VERSION,
        "setup_script_sha256": _file_sha256(script_path),
        "repo_dir": str(repo_dir),
        "used_commit": used_commit,
        "model_profile": model_profile,
        "backend": "local_cuda" if _is_local_profile(model_profile) else "remote_api",
        "save_to_google_drive": bool(save_to_google_drive),
        "output_root": output_root,
        "process_id": os.getpid(),
        "setup_fingerprint": setup_fingerprint,
        "native_llama_server": {
            "source_ref": _native_source_ref(model_profile) if llama_server_binary else "",
            "binary": llama_server_binary,
        },
        "remote": {
            "base_url": "" if local_profile else _safe_remote_url(remote_base_url),
            "text_model": "" if local_profile else remote_text_model.strip(),
            "image_model": (
                ""
                if local_profile
                else remote_image_model.strip() or remote_text_model.strip()
            ),
            "speech_model": (
                ""
                if local_profile
                else remote_speech_model.strip() or remote_text_model.strip()
            ),
        },
        "runtime": _runtime_details(torch),
        "packages": {
            name: _installed_version(name)
            for name in (
                "torch",
                "transformers",
                "flash-linear-attention",
                "causal-conv1d",
            )
        },
    }


def _start_bootstrap_memory_monitor(checkout: Path) -> Any:
    """Start a stdlib-only RAM sampler before pip or the CUDA stack is imported."""
    source = checkout / "minecraft_mod_ai" / "runtime_memory_watchdog.py"
    spec = importlib.util.spec_from_file_location("_mmm_bootstrap_memory_monitor", source)
    if spec is None or spec.loader is None:
        raise RuntimeError("COLAB_RAM_MONITOR_IMPORT_FAILED")
    monitor = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(monitor)
    previous = monitor.previous_kernel_crash_diagnostic()
    if previous:
        print("COLAB_PREVIOUS_KERNEL_MEMORY: " + json.dumps(previous, sort_keys=True), flush=True)
        orphan = monitor.cleanup_orphaned_managed_process()
        if orphan:
            print("COLAB_ORPHAN_CLEANUP: " + json.dumps(orphan, sort_keys=True), flush=True)
    monitor.start_kernel_memory_watchdog()
    return monitor


def assert_checkout_contains_current_main(
    repo_dir: str | Path, used_commit: str,
) -> str:
    """Refuse stale production branches *before* model/toolchain spending.

    Fetch only the current main commit; require it to be an ancestor of the
    checkout actually selected in Colab. Never reset a branch or silently
    discard intentionally authored work. Offline/uncertain provenance fails
    before generating potentially hours of unrepeatable model artifacts.
    """
    checkout = Path(repo_dir).resolve()
    git = ["git", "-C", str(checkout)]
    try:
        fetched = subprocess.run(
            [*git, "fetch", "--no-tags", "--quiet", "origin", "main"],
            check=False, capture_output=True, text=True, timeout=90,
        )
        if fetched.returncode != 0:
            raise RuntimeError("COLAB_MAIN_FRESHNESS_UNVERIFIED: origin/main fetch failed")
        current_main = subprocess.run(
            [*git, "rev-parse", "--verify", "FETCH_HEAD^{commit}"],
            check=False, capture_output=True, text=True, timeout=15,
        )
        if current_main.returncode != 0:
            raise RuntimeError("COLAB_MAIN_FRESHNESS_UNVERIFIED: origin/main has no commit")
        main_sha = current_main.stdout.strip()
        ancestry = subprocess.run(
            [*git, "merge-base", "--is-ancestor", main_sha, used_commit],
            check=False, capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("COLAB_MAIN_FRESHNESS_UNVERIFIED: cannot verify origin/main") from exc
    if ancestry.returncode == 1:
        raise RuntimeError(
            "COLAB_SOURCE_BEHIND_MAIN: selected=" + used_commit[:12]
            + " origin/main=" + main_sha[:12]
            + ". The selected branch is missing main fixes. Change REPO_REF "
            "to main or integrate the latest main before creating a plan/JAR."
        )
    if ancestry.returncode != 0:
        raise RuntimeError(
            "COLAB_MAIN_FRESHNESS_UNVERIFIED: cannot establish source ancestry"
        )
    print(
        "COLAB_MAIN_ANCESTRY_PREFLIGHT: git=" + used_commit[:12]
        + " main=" + main_sha[:12] + " status=PASS", flush=True,
    )
    return main_sha


def _colab_plan_run_context(
    state: Mapping[str, Any], repo_dir: str | Path, used_commit: str,
    run_configuration: Mapping[str, Any],
) -> dict[str, Any]:
    """Bind the run to the exact installed source and in-process setup."""
    checkout = Path(repo_dir).resolve()
    receipt = state.get("receipt")
    if (not isinstance(receipt, Mapping)
            or receipt.get("used_commit") != used_commit
            or receipt.get("process_id") != os.getpid()
            or not state.get("setup_fingerprint")
            or receipt.get("setup_fingerprint") != state["setup_fingerprint"]
            or _git_head(checkout) != used_commit
            or _tracked_changes(checkout)):
        raise RuntimeError("COLAB_PLAN_RUN_SETUP_DRIFT: rerun setup and load the saved plan")
    return {
        "repo_dir": str(checkout),
        "used_commit": used_commit,
        "process_id": os.getpid(),
        "setup_receipt_sha256": hashlib.sha256(_canonical_json(receipt).encode()).hexdigest(),
        "run_configuration": json.loads(_canonical_json(run_configuration)),
    }


def begin_colab_plan_run(
    state: Mapping[str, Any], *, repo_dir: str | Path, used_commit: str,
    run_configuration: Mapping[str, Any],
) -> dict[str, Any]:
    """Require current main at admission, then pin one immutable run revision."""
    context = _colab_plan_run_context(state, repo_dir, used_commit, run_configuration)
    main_sha = assert_checkout_contains_current_main(repo_dir, used_commit)
    return {"schema": "mmm/colab-plan-run-v1", "context": context,
            "main_at_admission": main_sha}


def _assert_colab_plan_run_context(
    admission: Mapping[str, Any], state: Mapping[str, Any], *,
    repo_dir: str | Path, used_commit: str, run_configuration: Mapping[str, Any],
) -> None:
    if (not isinstance(admission, Mapping)
            or admission.get("schema") != "mmm/colab-plan-run-v1"
            or admission.get("context") != _colab_plan_run_context(
                state, repo_dir, used_commit, run_configuration)):
        raise RuntimeError("COLAB_PLAN_RUN_CONTEXT_DRIFT: rerun setup and load the saved plan")
    main_sha = admission.get("main_at_admission")
    if (not isinstance(main_sha, str) or len(main_sha) != 40
            or any(c not in "0123456789abcdef" for c in main_sha)):
        raise RuntimeError("COLAB_PLAN_RUN_ADMISSION_MISSING")
    try:
        ancestry = subprocess.run(
            ["git", "-C", str(Path(repo_dir).resolve()), "merge-base",
             "--is-ancestor", main_sha, used_commit],
            check=False, capture_output=True, text=True, timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError("COLAB_PLAN_RUN_ADMISSION_UNVERIFIED") from exc
    if ancestry.returncode != 0:
        raise RuntimeError("COLAB_PLAN_RUN_ADMISSION_UNVERIFIED")


def _colab_plan_identity(plan_path: str | Path, proposal: Any) -> dict[str, str]:
    path = Path(plan_path).expanduser().resolve()
    if not path.is_file() or not callable(getattr(proposal, "to_dict", None)):
        raise RuntimeError("COLAB_PLAN_RUN_PLAN_MISSING: reload the approved saved plan")
    payload = proposal.to_dict()
    if not isinstance(payload, Mapping):
        raise RuntimeError("COLAB_PLAN_RUN_PROPOSAL_INVALID")
    return {
        "plan_path": str(path),
        "plan_sha256": _file_sha256(path),
        "proposal_sha256": hashlib.sha256(_canonical_json(payload).encode()).hexdigest(),
    }


def seal_colab_plan_run(
    admission: Mapping[str, Any], state: Mapping[str, Any], *,
    repo_dir: str | Path, used_commit: str, run_configuration: Mapping[str, Any],
    plan_path: str | Path, proposal: Any,
) -> dict[str, Any]:
    """Bind the actual saved file and the approved in-memory build input."""
    _assert_colab_plan_run_context(admission, state, repo_dir=repo_dir,
        used_commit=used_commit, run_configuration=run_configuration)
    sealed = {**admission, "plan": _colab_plan_identity(plan_path, proposal)}
    print("COLAB_PLAN_SOURCE_PINNED: git=" + used_commit
          + " main_at_admission=" + admission["main_at_admission"]
          + " plan_sha256=" + sealed["plan"]["plan_sha256"], flush=True)
    return sealed


def assert_colab_plan_run(
    sealed: Mapping[str, Any], state: Mapping[str, Any], *,
    repo_dir: str | Path, used_commit: str, run_configuration: Mapping[str, Any],
    plan_path: str | Path, proposal: Any,
) -> None:
    """Build only the same admitted plan on the same installed revision.

    A newer remote main is not a change to this already-admitted checkout.
    Never fetch/reset/upgrade the engine under an approved in-memory plan.
    A new run (including Execute recovery) still requires fresh-main admission.
    """
    _assert_colab_plan_run_context(sealed, state, repo_dir=repo_dir,
        used_commit=used_commit, run_configuration=run_configuration)
    if sealed.get("plan") != _colab_plan_identity(plan_path, proposal):
        raise RuntimeError("COLAB_PLAN_RUN_PLAN_DRIFT: reload the approved saved plan")
    print("COLAB_BUILD_SOURCE_PINNED: git=" + used_commit
          + " main_at_admission=" + sealed["main_at_admission"]
          + " plan_sha256=" + sealed["plan"]["plan_sha256"]
          + " status=PASS; new runs require current main", flush=True)


def setup_colab_runtime(
    *,
    repo_dir: str | Path,
    used_commit: str,
    model_profile: str,
    save_to_google_drive: bool,
    remote_base_url: str = "",
    remote_text_model: str = "",
    remote_image_model: str = "",
    remote_speech_model: str = "",
    transformers_was_loaded: bool = False,
    engine_was_loaded: bool = False,
    engine_module_file: str = "",
    previous_commit: str = "",
) -> dict[str, Any]:
    """Install and verify the pulled M.M.M checkout in the current Colab process."""

    del transformers_was_loaded
    profile = model_profile.strip()
    if not profile:
        raise ValueError("model_profile must be non-empty.")
    if profile == REMOTE_PROFILE:
        remote_base_url = _validated_remote_url(remote_base_url)
        remote_text_model = remote_text_model.strip()
        if not remote_text_model:
            raise ValueError("remote_quality requires a text model name.")

    checkout = Path(repo_dir).resolve()
    commit = used_commit.strip()
    print("checkout: validating", flush=True)
    _validate_checkout(
        repo_dir=checkout,
        used_commit=commit,
        previous_commit=previous_commit,
        engine_was_loaded=engine_was_loaded,
        engine_module_file=engine_module_file,
    )
    # A selected development branch can be current *for its own name* but
    # dozens of fixes behind main. That was the 34th production log. Fail
    # before installing deps or invoking any expensive model request.
    assert_checkout_contains_current_main(checkout, commit)
    os.chdir(checkout)

    local_profile = _is_local_profile(profile)
    _reset_inactive_profile_state(local_profile=local_profile)
    # Install and check binary packages before importing torch/NumPy in this
    # kernel; replacing a loaded NumPy extension requires a session restart.
    os.environ["MMM_RUNTIME_STAGE"] = "setup_dependencies"
    bootstrap_monitor = _start_bootstrap_memory_monitor(checkout)
    try:
        _install_project(local_profile=local_profile)
        # Developer regression tests are optional, not a production startup
        # dependency. Actual dependency imports, Java compilation and runtime
        # checks retain their normal execution paths.
        if os.environ.get("MMM_RUN_OFFLINE_PREFLIGHT") == "1":
            import importlib.util
            preflight_path = checkout / "tools" / "production_offline_preflight.py"
            preflight_spec = importlib.util.spec_from_file_location(
                "_mmm_production_offline_preflight", preflight_path,
            )
            if preflight_spec is None or preflight_spec.loader is None:
                raise RuntimeError("PRODUCTION_OFFLINE_PREFLIGHT_MISSING")
            preflight_module = importlib.util.module_from_spec(preflight_spec)
            preflight_spec.loader.exec_module(preflight_module)
            preflight_module.run_offline_production_preflight(checkout)
        else:
            print("PRODUCTION_OFFLINE_PREFLIGHT: optional developer suite not requested", flush=True)
    finally:
        bootstrap_monitor.shutdown_kernel_memory_watchdog()
    # Record memory before GPU/model/toolchain initialization. The sampling
    # thread also survives across image and Gradle stages until kernel exit.
    from minecraft_mod_ai.runtime_memory_watchdog import (
        cleanup_orphaned_managed_process,
        previous_kernel_crash_diagnostic,
        start_kernel_memory_watchdog,
        assert_memory_headroom,
    )
    previous = previous_kernel_crash_diagnostic()
    if previous:
        print(
            "COLAB_PREVIOUS_KERNEL_MEMORY: "
            + json.dumps(previous, sort_keys=True),
            flush=True,
        )
        orphan = cleanup_orphaned_managed_process()
        if orphan:
            print("COLAB_ORPHAN_CLEANUP: " + json.dumps(orphan), flush=True)
    start_kernel_memory_watchdog()
    os.environ["MMM_RUNTIME_STAGE"] = "setup_native_cuda"
    assert_memory_headroom("post_install_pre_cuda")
    torch = None
    llama_server_binary = ""
    if local_profile:
        print("CUDA: checking", flush=True)
        torch = _require_local_cuda()
        llama_server_binary = _ensure_native_server(torch, source_ref=_native_source_ref(model_profile))
    os.environ["MMM_RUNTIME_STAGE"] = "setup_jdtls"
    _preflight_jdtls()
    if not local_profile:
        try:
            import torch as installed_torch
        except ImportError:
            installed_torch = None
        torch = installed_torch

    output_root = _configure_output(save_to_google_drive)
    if save_to_google_drive:
        os.environ["MMM_INCREMENTAL_CHECKPOINT_ROOT"] = str(
            Path(output_root) / ".mmm-progress" / "java"
        )
    else:
        os.environ.pop("MMM_INCREMENTAL_CHECKPOINT_ROOT", None)
    os.environ["MMM_BLOCKBENCH_WORKSPACE_ROOT"] = "/content"
    os.environ["MMM_ECOSYSTEM_DISCOVERY"] = "auto"
    if profile == REMOTE_PROFILE:
        _configure_remote(
            remote_base_url=remote_base_url,
            remote_text_model=remote_text_model,
            remote_image_model=remote_image_model,
            remote_speech_model=remote_speech_model,
        )

    fingerprint = setup_request_fingerprint(
        repo_dir=checkout,
        used_commit=commit,
        model_profile=profile,
        save_to_google_drive=save_to_google_drive,
        remote_base_url=remote_base_url,
        remote_text_model=remote_text_model,
        remote_image_model=remote_image_model,
        remote_speech_model=remote_speech_model,
    )
    receipt = _build_receipt(
        repo_dir=checkout,
        used_commit=commit,
        model_profile=profile,
        save_to_google_drive=save_to_google_drive,
        output_root=output_root,
        remote_base_url=remote_base_url,
        remote_text_model=remote_text_model,
        remote_image_model=remote_image_model,
        remote_speech_model=remote_speech_model,
        setup_fingerprint=fingerprint,
        torch=torch,
        llama_server_binary=llama_server_binary,
    )
    receipt_json = _canonical_json(receipt)
    os.environ["MMM_COLAB_SETUP_FINGERPRINT"] = fingerprint
    os.environ["MMM_COLAB_SETUP_RECEIPT"] = receipt_json

    runtime = receipt["runtime"]
    print("Setup source:", f"{SETUP_API_VERSION}@{commit[:12]}")
    print("Python:", runtime["python"])
    print("CPU workers available:", runtime["cpu_count"])
    if runtime.get("system_ram_total_bytes"):
        print(
            "System RAM available/total:",
            f"{runtime.get('system_ram_available_bytes', 0) / 2**30:.2f}/"
            f"{runtime['system_ram_total_bytes'] / 2**30:.2f} GiB",
        )
    print("CUDA:", runtime["cuda_available"])
    if runtime["cuda_available"]:
        print("GPU:", runtime["gpu"])
        print(
            "VRAM free/total:",
            f"{runtime['vram_free_bytes'] / 2**30:.2f}/"
            f"{runtime['vram_total_bytes'] / 2**30:.2f} GiB",
        )
        print("llama-server:", llama_server_binary)
    print("Setup fingerprint:", fingerprint)
    os.environ["MMM_RUNTIME_STAGE"] = "setup_complete"
    return {
        "repo_dir": str(checkout),
        "used_commit": commit,
        "output_root": output_root,
        "setup_fingerprint": fingerprint,
        "receipt": receipt,
    }


def assert_setup_state(
    state: Mapping[str, Any],
    *,
    repo_dir: str | Path,
    used_commit: str,
    model_profile: str,
    save_to_google_drive: bool,
    remote_base_url: str = "",
    remote_text_model: str = "",
    remote_image_model: str = "",
    remote_speech_model: str = "",
) -> None:
    """Fail if config, checkout, process, native server, or source changed after setup."""

    receipt = state.get("receipt")
    if not isinstance(receipt, Mapping):
        raise RuntimeError("Colab setup receipt is missing; rerun setup cell 2.")
    expected = setup_request_fingerprint(
        repo_dir=repo_dir,
        used_commit=used_commit,
        model_profile=model_profile,
        save_to_google_drive=save_to_google_drive,
        remote_base_url=remote_base_url,
        remote_text_model=remote_text_model,
        remote_image_model=remote_image_model,
        remote_speech_model=remote_speech_model,
    )
    actual_head = _git_head(Path(repo_dir).resolve())
    tracked_changes = _tracked_changes(Path(repo_dir).resolve())
    checks = {
        "state fingerprint": state.get("setup_fingerprint"),
        "receipt fingerprint": receipt.get("setup_fingerprint"),
        "environment fingerprint": os.environ.get("MMM_COLAB_SETUP_FINGERPRINT"),
    }
    mismatched = [name for name, value in checks.items() if value != expected]
    if mismatched:
        raise RuntimeError(
            "Colab configuration changed after setup ("
            + ", ".join(mismatched)
            + "). Rerun setup cell 2 before planning or building."
        )
    if model_profile.strip() == REMOTE_PROFILE:
        _assert_remote_environment(
            remote_base_url=remote_base_url,
            remote_text_model=remote_text_model,
            remote_image_model=remote_image_model,
            remote_speech_model=remote_speech_model,
        )
    else:
        native = receipt.get("native_llama_server")
        binary = str(native.get("binary", "")) if isinstance(native, Mapping) else ""
        ok, detail = _verify_native_server(Path(binary), source_ref=_native_source_ref(model_profile)) if binary else (False, "missing")
        if not ok or os.environ.get("MMM_LLAMA_SERVER_BIN") != binary:
            raise RuntimeError(
                "Native llama-server changed or is unavailable after setup: "
                + detail
                + ". Rerun setup cell 2."
            )
    if actual_head != used_commit or receipt.get("used_commit") != used_commit:
        raise RuntimeError(
            "The Git checkout changed after setup. Rerun setup cell 2 before planning "
            "or building."
        )
    if tracked_changes:
        raise RuntimeError(
            "Tracked engine source changed after setup. Rerun setup cell 2 from a "
            "clean GitLab checkout."
        )
    if receipt.get("process_id") != os.getpid():
        raise RuntimeError(
            "This setup receipt belongs to another Python runtime. Rerun setup cell 2."
        )
    script_path = Path(__file__).resolve()
    if receipt.get("setup_script_sha256") != _file_sha256(script_path):
        raise RuntimeError(
            "The source-owned Colab setup script changed after setup. Rerun setup cell 2."
        )
    if os.environ.get("MMM_COLAB_SETUP_RECEIPT") != _canonical_json(receipt):
        raise RuntimeError(
            "The Colab setup receipt was replaced or cleared. Rerun setup cell 2."
        )
