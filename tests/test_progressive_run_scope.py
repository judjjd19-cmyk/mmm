"""A failed Colab run may download its own partial JAR, never an older mod."""
from __future__ import annotations

import hashlib
import json
import sys
import types
import zipfile
from pathlib import Path
from unittest.mock import patch

from minecraft_mod_ai.colab_run_modes import (
    _download_latest_progressive_candidate,
    download_failure_logs,
)


def _candidate(run_root: Path, *, marker: str) -> Path:
    root = run_root / "progressive-builds"
    jar = root / "jars" / "candidate-0001.jar"
    jar.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(jar, "w") as archive:
        archive.writestr("fabric.mod.json", json.dumps({"id": marker}))
    sha = hashlib.sha256(jar.read_bytes()).hexdigest()
    (root / "index.json").write_text(json.dumps({
        "schema": "mmm/progressive-build-index-v1",
        "latest_verified_build_only_jar": str(jar.resolve()),
        "candidates": [{
            "status": "BUILD_ONLY",
            "jar_path": str(jar.resolve()),
            "jar_sha256": sha,
        }],
    }), encoding="utf-8")
    return jar


def _colab_downloads():
    captures = []
    google = types.ModuleType("google")
    google.__path__ = []
    colab = types.ModuleType("google.colab")
    colab.files = types.SimpleNamespace(download=lambda path: captures.append(path))
    google.colab = colab
    return captures, patch.dict(sys.modules, {"google": google, "google.colab": colab})


def test_download_uses_exact_run_not_another_newer_or_older_run(tmp_path):
    workspace = tmp_path / "workspace"
    first = _candidate(workspace / "complete-colab-run", marker="old")
    current = _candidate(workspace / "complete-colab-run-revision-2", marker="new")
    downloads, installed = _colab_downloads()
    with installed:
        _download_latest_progressive_candidate(current.parent.parent.parent)
    assert downloads == [str(current.resolve())]
    assert str(first) not in downloads


def test_missing_current_run_never_falls_back_to_older_run(tmp_path):
    workspace = tmp_path / "workspace"
    _candidate(workspace / "complete-colab-run", marker="old")
    empty = workspace / "complete-colab-run-revision-2"
    empty.mkdir()
    downloads, installed = _colab_downloads()
    with installed:
        _download_latest_progressive_candidate(empty)
    assert downloads == []


def test_production_diagnostics_download_current_run_even_with_separate_output(tmp_path):
    from minecraft_mod_ai.root_cause_trace import durable_trace_path

    workspace = tmp_path / "working"
    run_root = workspace / "complete-colab-run"
    current = _candidate(run_root, marker="new")
    _candidate(workspace / "complete-colab-run-revision-2", marker="other")
    saved_output = tmp_path / "drive-output"
    saved_output.mkdir()
    trace = tmp_path / "trace.jsonl"
    trace.write_text("trace", encoding="utf-8")
    downloads, installed = _colab_downloads()
    with installed, patch(
        "minecraft_mod_ai.root_cause_trace.durable_trace_path",
        return_value=trace,
    ):
        result = download_failure_logs(
            saved_output, stage="production", progressive_run_root=run_root,
        )
    assert result is not None and result.is_file()
    assert len(downloads) == 2
    assert downloads[0] == str(result)
    assert downloads[1] == str(current.resolve())


def test_download_rejects_same_run_symlink_alias(tmp_path):
    run_root = tmp_path / "complete-colab-run"
    actual = _candidate(run_root, marker="valid")
    alias = actual.with_name("candidate-0002.jar")
    try:
        alias.symlink_to(actual)
    except (OSError, NotImplementedError):
        import pytest
        pytest.skip("Symlink creation unavailable")
    index = run_root / "progressive-builds" / "index.json"
    status = json.loads(index.read_text(encoding="utf-8"))
    status["latest_verified_build_only_jar"] = str(alias)
    status["candidates"][0]["jar_path"] = str(alias)
    index.write_text(json.dumps(status), encoding="utf-8")
    downloads, installed = _colab_downloads()
    with installed:
        _download_latest_progressive_candidate(run_root)
    assert downloads == []


def test_both_colab_notebooks_pass_live_run_root_to_failure_handler():
    root = Path(__file__).resolve().parents[1]
    for name in (
        "M.M.M_Make_Mincraft_Mode_Colab.ipynb",
        "M.M.M_Runtime_Source_Producer_Test_Colab.ipynb",
    ):
        document = json.loads((root / name).read_text(encoding="utf-8"))
        contents = "\n".join(
            "".join(cell.get("source", ()))
            for cell in document.get("cells", ())
        )
        assert "progressive_run_root=_progressive_run_root" in contents
        assert '_active_run_root' in contents
