from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_setup_module():
    path = ROOT / "tools" / "colab_runtime_setup.py"
    spec = importlib.util.spec_from_file_location("mmm_colab_runtime_setup_integration_test", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_torch(*, module_file: str = ""):
    return SimpleNamespace(
        __file__=module_file,
        cuda=SimpleNamespace(
            get_device_capability=lambda _index: (7, 5),
        ),
    )


def test_prebuilt_success_never_touches_source_build_toolchain(monkeypatch, tmp_path: Path) -> None:
    module = _load_setup_module()
    binary = tmp_path / "prebuilt" / "bin" / "llama-server"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"native")
    binary.chmod(0o755)

    monkeypatch.setattr(module, "_find_verified_native_server", lambda: None)
    monkeypatch.setattr(
        module,
        "_ensure_prebuilt_native_server",
        lambda *, cuda_arch: str(binary),
    )
    monkeypatch.setattr(module, "_verify_native_server", lambda _path: (True, "verified"))
    monkeypatch.setattr(
        module.shutil,
        "which",
        lambda name: (_ for _ in ()).throw(AssertionError(f"source tool queried: {name}")),
    )

    resolved = module._ensure_native_server(_fake_torch())

    assert resolved == str(binary.resolve())
    assert os.environ["MMM_LLAMA_SERVER_BIN"] == str(binary.resolve())


def test_unpublished_ci_package_fails_explicitly_without_colab_compilation(
    monkeypatch, tmp_path: Path,
) -> None:
    module = _load_setup_module()
    monkeypatch.setattr(module, "_ensure_prebuilt_native_server",
                        lambda *, cuda_arch: None)
    monkeypatch.setenv("MMM_LLAMA_ALLOW_SOURCE_BUILD", "1")
    monkeypatch.setenv("MMM_COLAB_BAKED_CACHE_DIR", str(tmp_path / "drive"))
    monkeypatch.setattr(module, "_prepare_native_source",
                        lambda *_: pytest.fail("Colab must not compile CUDA"))
    monkeypatch.setattr(module.shutil, "which",
                        lambda *_: pytest.fail("Colab must not query toolchains"))
    with pytest.raises(RuntimeError, match="GITLAB_CI_NATIVE_PACKAGE_UNPUBLISHED: CUDA SM75"):
        module._ensure_native_server(_fake_torch())


def test_bundle_loader_is_source_local_and_exposes_verified_installer() -> None:
    module = _load_setup_module()
    bundle = module._load_native_bundle_module()
    assert callable(bundle.ensure_prebuilt_native_server)
    assert bundle.BUNDLE_SCHEMA_VERSION == "mmm/native-llama-cuda-bundle-v4-immutable"
    assert bundle.BUNDLE_RELEASE_TAG == "native-llama-1579b02-cuda12.4-max-v4-immutable"

def test_cuda_wheel_library_dirs_are_exported_before_prebuilt_linkage(
    monkeypatch,
    tmp_path: Path,
) -> None:
    module = _load_setup_module()
    site = tmp_path / "site-packages"
    torch_pkg = site / "torch"
    torch_lib = torch_pkg / "lib"
    runtime_lib = site / "nvidia" / "cuda_runtime" / "lib"
    cublas_lib = site / "nvidia" / "cublas" / "lib"
    for directory in (torch_pkg, torch_lib, runtime_lib, cublas_lib):
        directory.mkdir(parents=True, exist_ok=True)
    (runtime_lib / "libcudart.so.12").write_bytes(b"runtime")
    (cublas_lib / "libcublas.so.12").write_bytes(b"cublas")

    specs = {
        "nvidia.cuda_runtime": SimpleNamespace(
            submodule_search_locations=[str(runtime_lib.parent)],
            origin=str(runtime_lib.parent / "__init__.py"),
        ),
        "nvidia.cublas": SimpleNamespace(
            submodule_search_locations=[str(cublas_lib.parent)],
            origin=str(cublas_lib.parent / "__init__.py"),
        ),
    }
    monkeypatch.setattr(
        module.importlib.util,
        "find_spec",
        lambda name: specs.get(name),
    )
    existing = str((tmp_path / "existing libs").resolve())
    monkeypatch.setenv("LD_LIBRARY_PATH", existing)

    found = module._activate_cuda_runtime_library_path(
        _fake_torch(module_file=str(torch_pkg / "__init__.py"))
    )

    assert torch_lib.resolve() in found
    assert runtime_lib.resolve() in found
    assert cublas_lib.resolve() in found
    exported = os.environ["LD_LIBRARY_PATH"].split(os.pathsep)
    assert str(runtime_lib.resolve()) in exported
    assert str(cublas_lib.resolve()) in exported
    assert exported[-1] == existing
    assert len(exported) == len(set(exported))


def test_native_server_activates_cuda_runtime_before_bundle_probe(
    monkeypatch,
    tmp_path: Path,
) -> None:
    module = _load_setup_module()
    binary = tmp_path / "prebuilt" / "bin" / "llama-server"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"native")
    binary.chmod(0o755)
    events: list[str] = []

    monkeypatch.setattr(
        module,
        "_activate_cuda_runtime_library_path",
        lambda _torch: events.append("cuda-path") or (),
    )
    monkeypatch.setattr(
        module,
        "_find_verified_native_server",
        lambda: events.append("existing-probe") or None,
    )
    monkeypatch.setattr(
        module,
        "_ensure_prebuilt_native_server",
        lambda *, cuda_arch: events.append("prebuilt-probe") or str(binary),
    )
    monkeypatch.setattr(module, "_verify_native_server", lambda _path: (True, "verified"))

    module._ensure_native_server(_fake_torch())

    assert events == ["cuda-path", "prebuilt-probe"]



def test_missing_gitlab_prebuilt_does_not_mask_corrupt_asset(monkeypatch):
    module = _load_setup_module()
    monkeypatch.setattr(module, "_find_verified_native_server", lambda: None)
    monkeypatch.setattr(module, "_ensure_prebuilt_native_server",
                        lambda *, cuda_arch: (_ for _ in ()).throw(
                            RuntimeError("prebuilt native llama archive checksum mismatch")))
    monkeypatch.setenv("MMM_LLAMA_ALLOW_SOURCE_BUILD", "1")
    monkeypatch.setattr(module, "_prepare_native_source",
                        lambda _: pytest.fail("must not compile after checksum mismatch"))
    with pytest.raises(RuntimeError, match="checksum mismatch"):
        module._ensure_native_server(_fake_torch())


def test_unmanaged_existing_binary_never_bypasses_ci_manifest(monkeypatch, tmp_path):
    module = _load_setup_module()
    local = tmp_path / "llama-server"
    local.write_bytes(b"not a GitLab CI package")
    local.chmod(0o755)
    monkeypatch.setattr(module, "_find_verified_native_server", lambda: local)
    monkeypatch.setattr(module, "_ensure_prebuilt_native_server",
                        lambda *, cuda_arch: None)
    with pytest.raises(RuntimeError, match="GITLAB_CI_NATIVE_PACKAGE_UNPUBLISHED"):
        module._ensure_native_server(_fake_torch())


