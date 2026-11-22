"""Partial output must be compiled, scoped and verified; never a release."""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace

from minecraft_mod_ai.colab_run_modes import build_result_download_target
from minecraft_mod_ai.complete_orchestrator import CompletePipelineResult
from minecraft_mod_ai.partial_artifact_contract import verified_partial_artifact


def _candidate(root: Path, *, mod_id: str = "fixture", nodes=("feature-1",)) -> Path:
    out = root / "progressive-builds"
    jar = out / "jars" / "candidate-0001.jar"
    jar.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(jar, "w") as f:
        f.writestr("fabric.mod.json", json.dumps({"id": mod_id}))
    receipt = {
        "schema": "mmm/progressive-build-candidate-v1",
        "status": "BUILD_ONLY",
        "jar_path": str(jar.resolve()),
        "jar_sha256": hashlib.sha256(jar.read_bytes()).hexdigest(),
        "build_input_manifest_sha256": "sha256:" + "a" * 64,
        "completed_generation_nodes": list(nodes),
        "runtime_verified": False,
    }
    (out / "index.json").write_text(json.dumps({
        "schema": "mmm/progressive-build-index-v1",
        "latest_verified_build_only_jar": str(jar.resolve()),
        "candidates": [receipt],
    }), encoding="utf-8")
    return jar


def test_partial_artifact_uses_current_run_only(tmp_path):
    other = _candidate(tmp_path / "other")
    current = tmp_path / "current"
    current.mkdir()
    assert verified_partial_artifact(current, mod_id="fixture") is None
    ours = _candidate(current)
    result = verified_partial_artifact(current, mod_id="fixture")
    assert result is not None
    assert result["jar_path"] == str(ours.resolve())
    assert result["status"] == "BUILD_ONLY"
    assert result["runtime_verified"] is False
    assert result["jar_path"] != str(other.resolve())


def test_partial_artifact_rejects_wrong_mod_and_tampered_binary(tmp_path):
    jar = _candidate(tmp_path, mod_id="different")
    assert verified_partial_artifact(tmp_path, mod_id="fixture") is None
    jar.unlink()
    with zipfile.ZipFile(jar, "w") as archive:
        archive.writestr("fabric.mod.json", '{"id":"fixture"}')
    assert verified_partial_artifact(tmp_path, mod_id="fixture") is None


def test_partial_artifact_rejects_unverified_manifest(tmp_path):
    _candidate(tmp_path)
    path = tmp_path / "progressive-builds" / "index.json"
    index = json.loads(path.read_text(encoding="utf-8"))
    index["candidates"][0].pop("build_input_manifest_sha256")
    path.write_text(json.dumps(index), encoding="utf-8")
    assert verified_partial_artifact(tmp_path, mod_id="fixture") is None


def test_partial_artifact_rejects_symlink(tmp_path):
    jar = _candidate(tmp_path)
    alias = jar.with_name("alias.jar")
    try:
        alias.symlink_to(jar)
    except (OSError, NotImplementedError):
        import pytest
        pytest.skip("symlink creation unavailable")
    path = tmp_path / "progressive-builds" / "index.json"
    index = json.loads(path.read_text(encoding="utf-8"))
    index["candidates"][0]["jar_path"] = str(alias)
    index["latest_verified_build_only_jar"] = str(alias)
    path.write_text(json.dumps(index), encoding="utf-8")
    assert verified_partial_artifact(tmp_path, mod_id="fixture") is None


def test_partial_result_contract_is_build_only_and_colab_downloads_jar(tmp_path):
    jar = _candidate(tmp_path)
    payload = verified_partial_artifact(tmp_path, mod_id="fixture")
    assert payload is not None
    result = CompletePipelineResult(
        schema_version="mmm/complete-pipeline-result-v3",
        status="PARTIAL_BUILD_ONLY", project_root=str(tmp_path),
        release_zip=None, jar_path=payload["jar_path"],
        complete_proposal_hash="sha256:" + "b" * 64,
        source_validation={"status": "NOT_RUN"},
        build_report={
            "status": "BUILD_ONLY",
            "jar_sha256": "sha256:" + payload["jar_sha256"],
            "runtime_verified": False,
        },
        jar_validation=None, module_receipts=(),
        asset_receipt=None, blockbench_receipts=(),
        runtime_receipt=None, playtest_receipt=None, visual_receipt=None,
        distribution_receipt=None, unresolved_gates=("source:incomplete",),
        release_ready=False, work_graph_hash="sha256:" + "c" * 64,
        work_ledger_path=str(tmp_path / "ledger.sqlite"), run_resumed=False,
    )
    target, kind = build_result_download_target(result)
    assert target == jar.resolve()
    assert kind == "build_jar"
    assert result.to_dict()["release_ready"] is False
    assert result.to_dict()["status"] == "PARTIAL_BUILD_ONLY"