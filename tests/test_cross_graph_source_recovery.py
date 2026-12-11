"""Cross-graph recovery keeps source, not obsolete execution authority."""
import hashlib
import sqlite3
from types import SimpleNamespace

from minecraft_mod_ai.artifact_job_checkpoint import _write_record
from minecraft_mod_ai.cross_graph_source_recovery import (
    recover_source_candidate, write_recovery_origin, inherit_recovery_origin,
    prior_recovery_project,
)


def _sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def test_cross_graph_origin_requires_original_restored_ledger(tmp_path):
    old, new = tmp_path / "run", tmp_path / "run-revision-2"
    relative = "base/workspaces/demo"
    (old / relative).mkdir(parents=True)
    (new / relative).mkdir(parents=True)
    (old / ".minecraft_ai").mkdir()
    proposal = "sha256:" + "1" * 64
    graph = "sha256:" + "2" * 64
    with sqlite3.connect(old / ".minecraft_ai/work-ledger.sqlite3") as db:
        db.execute("CREATE TABLE metadata(key TEXT, value TEXT)")
        db.executemany("INSERT INTO metadata VALUES (?,?)", [
            ("proposal_hash", proposal), ("graph_hash", graph)])
    write_recovery_origin(old, origin_run="run", project=relative,
                          proposal_hash=proposal, graph_hash=graph)
    assert inherit_recovery_origin(old, new)
    assert prior_recovery_project(new, new / relative) == old / relative
    assert not (new / ".minecraft_ai/work-ledger.sqlite3").exists()
    assert prior_recovery_project(old, old / relative) is None


def test_candidate_reuse_only_exact_job_input_ports_and_source_hashes(tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    path = "src/main/java/example/Ready.java"
    companion = "src/main/java/example/Input.java"
    source = "package example; public class Ready {}"
    companion_source = "package example; public class Input {}"
    for base in (old, new):
        (base / companion).parent.mkdir(parents=True)
        (base / companion).write_text(companion_source)
    (old / path).write_text(source)
    job = SimpleNamespace(job_id="ready.implementation", context_id="target-context")
    spec = {"language": "java", "operation": "CREATE_FILE", "target_path": path,
            "slots": [{"name": "source"}], "bindings": {}}
    sha = _sha(source)
    record = {"status": "SUCCESS", "input_schema": "mmm/artifact-job-input-v2",
              "approved_input_hash": "approved", "dependency_hashes": {"p": "port"},
              "target_path": path, "after_hash": sha, "implementation_fingerprint": "old",
              "materialized_source_hashes": {companion: _sha(companion_source)},
              "receipt": {"status": "PASS", "job_id": job.job_id, "context_id": job.context_id,
                          "rendered_output": source,
                          "materialization": {"operation": "whole_file", "after_sha256": sha}}}
    _write_record(old, "jobs", job.job_id, record)
    _write_record(old, "paths", path, {"job_id": job.job_id, "sha256": sha,
                                      "job_checkpoint": record})
    kwargs = dict(approved_binding="approved", dependencies={"p": "port"},
                  source_hashes={companion: _sha(companion_source)}, implementation_fingerprint="new")
    assert recover_source_candidate(old, new, job, spec, **kwargs)["source"] == source
    # Native host registry contracts must be reconstructed on implementation
    # change; arbitrary old compilable bytes cannot replace the producer.
    for leaf in ("minecraft/effect/registry", "minecraft/particle/registry",
                 "minecraft/network_payload/registration"):
        native_spec = {**spec, "leaf_id": leaf, "bindings": {"minecraft_version": "26.2"}}
        assert recover_source_candidate(old, new, job, native_spec, **kwargs) is None
        assert recover_source_candidate(old, new, job, native_spec,
            **{**kwargs, "implementation_fingerprint": "old"})["source"] == source
    assert not (new / path).exists()
    assert recover_source_candidate(old, new, job, spec, **{**kwargs, "approved_binding": "changed"}) is None
    assert recover_source_candidate(old, new, job, spec, **{**kwargs, "dependencies": {}}) is None
    (new / companion).write_text("different")
    assert recover_source_candidate(old, new, job, spec, **kwargs) is None
    (new / companion).write_text(companion_source)
    (old / path).write_text("corrupted")
    assert recover_source_candidate(old, new, job, spec, **kwargs) is None


def test_shared_fragments_are_never_copied_as_whole_source(tmp_path):
    job = SimpleNamespace(job_id="shared")
    for operation in ("JAVA_PATCH", "JSON_MERGE", "REPLACE_FILE"):
        assert recover_source_candidate(tmp_path, tmp_path, job,
            {"language": "java", "operation": operation, "slots": [1]},
            approved_binding="x", dependencies={}, source_hashes={}, implementation_fingerprint="x") is None
