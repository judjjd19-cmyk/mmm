"""GitLab migration tests: no suspended-owner URL and verified user-owned caches."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MODULE_PATH = ROOT / "tools" / "colab_baked_cache.py"


def _module():
    spec = importlib.util.spec_from_file_location("mmm_test_colab_baked_cache", MODULE_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _cell(notebook, index):
    value = notebook["cells"][index]["source"]
    return "".join(value) if isinstance(value, list) else value


def test_colab_uses_gitlab_and_safe_main_update():
    notebook = json.loads((ROOT / "M.M.M_Make_Mincraft_Mode_Colab.ipynb").read_text(encoding="utf-8"))
    install = _cell(notebook, 2)
    assert 'https://gitlab.com/judjjd19/mmm.git' in install
    assert '"fetch", "--no-tags", "origin", REPO_REF' in install
    assert '"rev-parse", "FETCH_HEAD"' in install
    assert '"checkout", "--detach", EXPECTED_COMMIT' in install
    assert 'USED_COMMIT != EXPECTED_COMMIT' in install
    assert "COLAB_SOURCE_REF_DRIFT" in install
    assert '"clean", "-fd"' not in install
    assert '"reset", "--hard"' not in install
    assert "restore_gradle_archives" not in install
    assert "MMM_LLAMA_ALLOW_SOURCE_BUILD" in install
    assert "save_gradle_archives" not in "\n".join(_cell(notebook, x) for x in range(len(notebook["cells"])))


def test_runtime_uses_gitlab_packages_not_suspended_owner():
    native = (ROOT / "tools" / "native_llama_bundle.py").read_text(encoding="utf-8")
    gradle = (ROOT / "minecraft_mod_ai" / "verified_scaffold_registry.py").read_text(encoding="utf-8")
    for source in (native, gradle):
        assert "gitlab.com/api/v4/projects/88654908/packages/generic" in source
        assert "github.com/jujumelona/M.M.M" not in source
    runtime = (ROOT / "tools" / "colab_runtime_setup.py").read_text(encoding="utf-8")
    native_setup = runtime[runtime.index("def _ensure_native_server"):runtime.index("def _native_numpy_constraints")]
    assert "restore_native_archive" not in native_setup
    assert "save_native_archive" not in native_setup


def test_native_archive_preserves_provenance_and_detects_tampering(tmp_path, monkeypatch):
    helper = _module()
    root = tmp_path / "drive"
    lib = tmp_path / "build" / "bin"
    lib.mkdir(parents=True)
    binary = lib / "llama-server"
    binary.write_bytes(b"#!/bin/sh\necho pinned test\n")
    binary.chmod(0o755)
    (lib / "libggml-cuda.so").write_bytes(b"dummy cuda library")
    source_ref = "d81235049384534c167caea52b85a694f6103d14"
    p = helper.save_native_archive(root, binary=binary, cuda_arch="75", source_ref=source_ref)
    assert p.exists()
    assert p.with_name(p.name + ".sha256").is_file()
    monkeypatch.setenv("MMM_NATIVE_RUNTIME_CACHE_DIR", str(tmp_path / "runtime"))
    restored = helper.restore_native_archive(root, cuda_arch="75", source_ref=source_ref)
    assert restored and restored.read_bytes() == binary.read_bytes()
    # POSIX execute bits are not represented by Windows stat/chmod.
    if os.name != "nt":
        assert restored.stat().st_mode & 0o111
    assert (restored.parent / "libggml-cuda.so").read_bytes() == b"dummy cuda library"
    assert helper.restore_native_archive(root, cuda_arch="89", source_ref=source_ref) is None
    p.write_bytes(p.read_bytes() + b"corruption")
    with pytest.raises(RuntimeError, match="checksum mismatch"):
        helper.restore_native_archive(root, cuda_arch="75", source_ref=source_ref)


def test_gradle_cache_only_uses_pinned_checksum(tmp_path, monkeypatch):
    helper = _module()
    drive = tmp_path / "drive"
    local = tmp_path / "cache"
    monkeypatch.setenv("MMM_GRADLE_CACHE_DIR", str(local))
    good = b"test gradle distribution"
    digest = hashlib.sha256(good).hexdigest()
    monkeypatch.setattr(helper, "_pins", lambda: ({"7.6": digest}, {}))
    src = drive / "gradle" / "gradle-7.6-bin.zip"
    src.parent.mkdir(parents=True)
    src.write_bytes(good)
    assert helper.restore_gradle_archives(drive) == ["gradle-7.6-bin.zip"]
    assert (local / src.name).read_bytes() == good
    assert helper.save_gradle_archives(drive) == []
    src.write_bytes(b"tampered")
    (local / src.name).unlink()
    assert helper.restore_gradle_archives(drive) == []
