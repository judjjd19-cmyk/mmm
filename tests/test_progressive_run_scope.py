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
    build_run_download_zip,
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
    plan = saved_output / "proposal.json"
    plan.write_bytes(b'{"schema":"mmm/authored-plan-v2"}')
    failure = run_root / "base/workspaces/example/.minecraft_ai/construction-failures.json"
    failure.parent.mkdir(parents=True)
    failure.write_bytes(b'{"failed_nodes":["source-job"]}')
    downloads, installed = _colab_downloads()
    with installed, patch(
        "minecraft_mod_ai.root_cause_trace.durable_trace_path",
        return_value=trace,
    ):
        result = download_failure_logs(
            saved_output, stage="production", progressive_run_root=run_root,
            plan_path=plan, repo_commit="run-commit",
        )
    assert result is not None and result.is_file()
    assert downloads == [str(result)]
    with zipfile.ZipFile(result) as archive:
        assert archive.read("plan/proposal.json") == plan.read_bytes()
        assert archive.read("artifacts/" + current.name) == current.read_bytes()
        assert archive.read("traces/trace.jsonl") == trace.read_bytes()
        assert archive.read("failure/" + failure.relative_to(run_root).as_posix()) == failure.read_bytes()
        receipt = json.loads(archive.read("run.json"))
        assert receipt["repo_commit"] == "run-commit"
        assert receipt["artifact_kind"] == "progressive_build_only_jar"


def test_plan_only_and_partial_result_package_exact_input(tmp_path):
    root = tmp_path / "run"
    candidate = _candidate(root, marker="partial")
    plan = tmp_path / "uploaded-replay.json"
    plan.write_bytes(b'{"schema":"mmm/authored-plan-v2"}')
    plan_zip = build_run_download_zip(tmp_path, plan_path=plan)
    with zipfile.ZipFile(plan_zip) as archive:
        assert archive.namelist() == ["plan/proposal.json", "run.json"]
        assert archive.read("plan/proposal.json") == plan.read_bytes()

    result = types.SimpleNamespace(jar_path=str(candidate), status="PARTIAL_BUILD_ONLY",
                                   unresolved_gates=["source:incomplete"])
    trace = tmp_path / "trace.jsonl"
    trace.write_text("trace", encoding="utf-8")
    with patch("minecraft_mod_ai.root_cause_trace.durable_trace_path", return_value=trace):
        bundle = build_run_download_zip(tmp_path, plan_path=plan, build_result=result,
                                        progressive_run_root=root)
    with zipfile.ZipFile(bundle) as archive:
        assert archive.read("plan/proposal.json") == plan.read_bytes()
        assert archive.read("artifacts/" + candidate.name) == candidate.read_bytes()
        assert archive.read("traces/trace.jsonl") == trace.read_bytes()
        assert json.loads(archive.read("run.json"))["unresolved_gates"] == ["source:incomplete"]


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


def test_recovery_epoch_excludes_stale_candidate(tmp_path):
    import sqlite3
    from minecraft_mod_ai.colab_run_modes import _latest_progressive_candidate
    from minecraft_mod_ai.generation_source_recovery import _META, _epochs_from_attempts

    run = tmp_path / "run"
    candidate = _candidate(run, marker="partial")
    index = run / "progressive-builds/index.json"
    status = json.loads(index.read_text(encoding="utf-8"))
    status["candidates"][0].update(completed_generation_nodes=["producer"],
                                   runtime_verified=False, work_graph_hash="graph")
    index.write_text(json.dumps(status), encoding="utf-8")
    ledger = run / ".minecraft_ai/work-ledger.sqlite3"
    ledger.parent.mkdir()
    history = [{"impacted_node_ids": ["producer"], "fingerprint": "repaired"}]
    with sqlite3.connect(ledger) as db:
        db.execute("CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT)")
        db.execute("CREATE TABLE tasks(node_id TEXT,state TEXT)")
        db.execute("INSERT INTO metadata VALUES ('graph_hash','graph')")
        db.execute("INSERT INTO metadata VALUES (?,?)", (_META + ":graph",
                   json.dumps({"graph_hash": "graph", "attempts": history})))
        db.execute("INSERT INTO tasks VALUES ('producer','succeeded')")
    assert _latest_progressive_candidate(run) is None
    status["candidates"][0]["node_recovery_epochs"] = _epochs_from_attempts(history)
    index.write_text(json.dumps(status), encoding="utf-8")
    assert _latest_progressive_candidate(run) == candidate.resolve()


def test_resumed_graph_rejects_jars_from_an_earlier_implementation(tmp_path):
    from dataclasses import replace
    from minecraft_mod_ai.colab_run_modes import _latest_progressive_candidate
    from minecraft_mod_ai.partial_artifact_contract import verified_partial_artifact
    from minecraft_mod_ai.work_graph import DurableWorkLedger, WorkGraphPlan, WorkNode

    jar = _candidate(tmp_path, marker="fixture")
    index = tmp_path / "progressive-builds/index.json"
    status = json.loads(index.read_text(encoding="utf-8"))
    status["candidates"][0].update(
        completed_generation_nodes=["producer"], runtime_verified=False,
        work_graph_hash="old-graph", build_input_manifest_sha256="sha256:" + "b" * 64,
    )
    index.write_text(json.dumps(status), encoding="utf-8")
    producer = WorkNode("producer", "generate:content", "old-input", (), {})
    old = WorkGraphPlan("mmm/production-work-graph-v1", "approval", "old-graph", 1, (producer,))
    ledger = DurableWorkLedger(tmp_path / ".minecraft_ai/work-ledger.sqlite3", proposal_hash="approval")
    ledger.sync_plan(old)
    ledger.begin("producer")
    ledger.succeed("producer", {"status": "SUCCEEDED"})
    assert _latest_progressive_candidate(tmp_path) == jar.resolve()
    assert verified_partial_artifact(tmp_path, mod_id="fixture", work_graph_hash=old.graph_hash)

    current = replace(old, graph_hash="new-graph", nodes=(replace(producer, input_hash="new-input"),))
    ledger.sync_plan(current)
    ledger.begin("producer")
    ledger.succeed("producer", {"status": "SUCCEEDED"})
    assert _latest_progressive_candidate(tmp_path) is None
    assert verified_partial_artifact(tmp_path, mod_id="fixture", work_graph_hash=current.graph_hash) is None
    assert jar.is_file()


def test_partial_source_result_saves_real_sources_without_old_jar(tmp_path):
    run = tmp_path / "run"
    _candidate(run, marker="stale")
    project = run / "base/workspaces/example"
    source = project / "src/main/java/example/Feature.java"
    source.parent.mkdir(parents=True)
    source.write_text("class Feature {}", encoding="utf-8")
    cache = project / "build/cache.bin"
    cache.parent.mkdir()
    cache.write_bytes(b"cache")
    result = types.SimpleNamespace(status="PARTIAL_SOURCE_ONLY",
        project_root=str(project), unresolved_gates=["source:incomplete"])
    plan = tmp_path / "proposal.json"
    plan.write_text("{}", encoding="utf-8")
    trace = tmp_path / "trace.jsonl"
    trace.write_text("trace", encoding="utf-8")
    with patch("minecraft_mod_ai.root_cause_trace.durable_trace_path", return_value=trace):
        output = build_run_download_zip(tmp_path, plan_path=plan, build_result=result,
                                        progressive_run_root=run)
    with zipfile.ZipFile(output) as archive:
        assert archive.read("partial-source/src/main/java/example/Feature.java") == b"class Feature {}"
        assert not any(name.startswith("artifacts/") or "cache.bin" in name for name in archive.namelist())
        assert json.loads(archive.read("run.json"))["status"] == "PARTIAL_SOURCE_ONLY"


def test_old_notebook_failure_zip_keeps_exact_production_input(tmp_path):
    from minecraft_mod_ai.colab_run_modes import production_input_snapshot
    snapshot = production_input_snapshot(tmp_path)
    snapshot.parent.mkdir()
    snapshot.write_text('{"approved_input":"current"}', encoding="utf-8")
    (tmp_path/"proposal.json").write_text('{"approved_input":"stale"}', encoding="utf-8")
    trace = tmp_path/"traces/root_cause.jsonl"
    trace.parent.mkdir()
    trace.write_text("", encoding="utf-8")
    with patch("minecraft_mod_ai.root_cause_trace.durable_trace_path", return_value=trace):
        output = download_failure_logs(tmp_path, stage="production")
    with zipfile.ZipFile(output) as archive:
        assert json.loads(archive.read("plan/proposal.json")) == {"approved_input":"current"}
        assert json.loads(archive.read("run.json"))["status"] == "FAILED"


def test_partial_build_zip_includes_source_replay_input_and_run_evidence(tmp_path, monkeypatch):
    from minecraft_mod_ai.colab_run_modes import production_execution_snapshot, production_input_snapshot

    output = tmp_path / "output"
    run = tmp_path / "live"
    candidate = _candidate(run, marker="partial")
    project = run / "base/workspaces/example"
    source = project / "src/main/java/example/Feature.java"
    source.parent.mkdir(parents=True)
    source.write_text("class Feature {}", encoding="utf-8")
    metadata = project / ".minecraft_ai"
    metadata.mkdir()
    (metadata / "construction-failures.json").write_text("{}", encoding="utf-8")
    (metadata / "production-receipts.jsonl").write_text("{}\n", encoding="utf-8")
    plan = tmp_path / "replay.json"
    plan.write_text('{"schema_version":"mmm/authored-plan-v2"}', encoding="utf-8")
    snapshot = production_input_snapshot(output)
    snapshot.parent.mkdir(parents=True)
    snapshot.write_text('{"input":"resolved"}', encoding="utf-8")
    execution = production_execution_snapshot(output)
    execution.write_text('{"modules":["ready","failed"]}', encoding="utf-8")
    monkeypatch.setattr("minecraft_mod_ai.runtime_memory_watchdog.read_last_snapshot",
                        lambda: {"pressure": "ok"})
    monkeypatch.setattr("minecraft_mod_ai.root_cause_trace.durable_trace_path",
                        lambda: run / "root_cause.jsonl")

    result = types.SimpleNamespace(
        jar_path=str(candidate), status="PARTIAL_BUILD_ONLY",
        project_root=str(project), unresolved_gates=["source:incomplete"],
    )
    target = build_run_download_zip(
        output, plan_path=plan, build_result=result, progressive_run_root=run,
        repo_commit="run-commit",
    )
    with zipfile.ZipFile(target) as archive:
        assert archive.read("artifacts/" + candidate.name) == candidate.read_bytes()
        assert archive.read("plan/proposal.json") == plan.read_bytes()
        assert archive.read("plan/production-input.json") == snapshot.read_bytes()
        assert archive.read("plan/execution-proposal.json") == execution.read_bytes()
        assert archive.read("partial-source/src/main/java/example/Feature.java") == source.read_bytes()
        assert "diagnostics/base/workspaces/example/.minecraft_ai/production-receipts.jsonl" in archive.namelist()
        assert "failure/base/workspaces/example/.minecraft_ai/construction-failures.json" in archive.namelist()
        assert json.loads(archive.read("diagnostics/runtime-memory-last.json")) == {"pressure": "ok"}
        assert json.loads(archive.read("run.json"))["status"] == "PARTIAL_BUILD_ONLY"
