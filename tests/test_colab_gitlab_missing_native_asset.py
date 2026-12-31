"""Unpublished GitLab native bundle is a cache miss, never a corrupt success."""
from __future__ import annotations

import importlib.util
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _module():
    path = ROOT / "tools/native_llama_bundle.py"
    spec = importlib.util.spec_from_file_location("mmm_native_bundle_missing_asset_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_unpublished_gitlab_checksum_returns_none_without_downloading_binary(monkeypatch, tmp_path):
    module = _module()
    # This tests the Linux CUDA registry contract, including on Windows CI.
    monkeypatch.setattr(module.platform, "system", lambda: "Linux")
    monkeypatch.setattr(module.platform, "machine", lambda: "x86_64")
    monkeypatch.setenv("MMM_LLAMA_PREBUILT", "1")
    monkeypatch.delenv("MMM_LLAMA_PREBUILT_URL", raising=False)
    monkeypatch.delenv("MMM_LLAMA_PREBUILT", raising=False)
    monkeypatch.setattr(module, "_cache_root", lambda **kwargs: tmp_path)
    monkeypatch.setattr(module, "_published_archive_sha256", lambda *args: None)
    monkeypatch.setattr(module, "_read_expected_sha256",
        lambda url, target: (_ for _ in ()).throw(
            urllib.error.HTTPError(url, 404, "Not Found", {}, None)))
    monkeypatch.setattr(module, "_download",
        lambda *args: pytest.fail("must not download an unlisted native bundle"))
    assert module.ensure_prebuilt_native_server(
        cuda_arch="75", source_ref="d81235049384534c167caea52b85a694f6103d14",
        verify=lambda *args: (True, "verified")) is None


def test_custom_url_missing_asset_is_not_silently_treated_as_normal_registry_miss(
        monkeypatch, tmp_path):
    module = _module()
    # This tests the Linux CUDA registry contract, including on Windows CI.
    monkeypatch.setattr(module.platform, "system", lambda: "Linux")
    monkeypatch.setattr(module.platform, "machine", lambda: "x86_64")
    monkeypatch.setenv("MMM_LLAMA_PREBUILT", "1")
    monkeypatch.setenv("MMM_LLAMA_PREBUILT_URL", "https://example.invalid/missing.tar.gz")
    monkeypatch.setattr(module, "_cache_root", lambda **kwargs: tmp_path)
    monkeypatch.setattr(module, "_published_archive_sha256", lambda *args: None)
    monkeypatch.setattr(module, "_read_expected_sha256",
        lambda url, target: (_ for _ in ()).throw(
            urllib.error.HTTPError(url, 404, "Not Found", {}, None)))
    with pytest.raises(urllib.error.HTTPError):
        module.ensure_prebuilt_native_server(
            cuda_arch="75", source_ref="d81235049384534c167caea52b85a694f6103d14",
            verify=lambda *args: (True, "verified"))


def test_notebook_default_build_fallback_is_explicit_and_persistent():
    import json
    notebook = json.loads(
        (ROOT / "M.M.M_Make_Mincraft_Mode_Colab.ipynb").read_text(encoding="utf-8")
    )
    config = next(cell for cell in notebook["cells"] if cell.get("id") == "configuration")
    source = "".join(config["source"])
    assert "PERSIST_BUILD_CACHE" not in source
    assert "ALLOW_FIRST_NATIVE_BUILD" not in source
    assert "SAVE_TO_GOOGLE_DRIVE = True" in source
    assert "REPO_URL" not in source  # repo checkout is handled in cell 2


def test_unsupported_platform_never_downloads_linux_bundle(monkeypatch):
    module = _module()
    monkeypatch.setattr(module.platform, "system", lambda: "Windows")
    monkeypatch.setenv("MMM_LLAMA_PREBUILT", "1")
    monkeypatch.setenv("MMM_LLAMA_PREBUILT_URL", "https://example.invalid/custom.tar.gz")
    monkeypatch.setattr(module, "_download", lambda *a: pytest.fail("unsupported native platform"))
    assert module.ensure_prebuilt_native_server(
        cuda_arch="75", source_ref="fixture", verify=lambda *args: (True, "verified")) is None
