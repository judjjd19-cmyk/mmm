"""Regression: resumed artifact shards preserve independently appended Java/JSON work.

The real failure in production-logs (32) was the older carrot key's historical
whole-file SHA after 20 legal ModItemIds.java patches. These tests use the
host materializers and genuine durable checkpoint envelopes, not an invented
"success" bypass. Game/runtime behavior remains a separate verification gate.
"""
from __future__ import annotations

from hashlib import sha256
import json

import pytest

from minecraft_mod_ai.artifact_graph_executor import (
    ArtifactGraphError, _validate_completed_job,
)
from minecraft_mod_ai.artifact_job import ArtifactJob
from minecraft_mod_ai.artifact_job_checkpoint import (
    _read_record, _write_record, _restore_checkpoint,
)
from minecraft_mod_ai.artifact_java_materialization import (
    checkpoint_java_patch_edge,
)
from minecraft_mod_ai.artifact_materializer import (
    materialize_java_patch, materialize_json_merge, materialize_whole_file,
)
from minecraft_mod_ai.artifact_ports import PortRegistry


@pytest.fixture(autouse=True)
def _avoid_unrelated_host_version_admission(monkeypatch):
    # The checkpoint+graph boundary is exercised with real output files and
    # checkpoint attestations, not a separately admitted Fabric HOST leaf.
    monkeypatch.setattr(
        "minecraft_mod_ai.resolved_version_context.execution_context",
        lambda _context, _job: None,
    )


def _record(root, job, mat, rendered, *, history=None):
    relative = job.target_path
    materialization = {
        "status": mat.status, "path": mat.target_path,
        "operation": mat.operation, "after_sha256": mat.after_sha256,
        "before_sha256": mat.before_sha256,
    }
    receipt = {
        "status": "PASS", "job_id": job.job_id, "target_file": relative,
        "rendered_output": rendered, "ports_published": {},
        "validations": [], "materialization": materialization,
    }
    checkpoint = {
        "status": "SUCCESS", "target_path": relative,
        "before_hash": mat.before_sha256,
        "after_hash": mat.after_sha256, "receipt": receipt,
    }
    if history is None:
        history = []
    edge = checkpoint_java_patch_edge(checkpoint, root, relative)
    if edge is not None:
        history.append(edge)
    _write_record(root, "paths", relative, {
        "sha256": mat.after_sha256, "job_id": job.job_id,
        "job_checkpoint": checkpoint,
        "java_patch_history": list(history),
    })
    _write_record(root, "jobs", job.job_id, checkpoint)
    return receipt


def _verify(job, receipt, root):
    _validate_completed_job(
        job, receipt, context={}, registry=PortRegistry(), base_dir=root,
    )


def test_20_consecutive_shared_java_patches_revalidate_early_receipts(tmp_path):
    """The production log's 20 item-key declarations sharing ModItemIds.java."""
    relative = "src/main/java/example/ModItemIds.java"
    path = tmp_path / relative
    path.parent.mkdir(parents=True)
    path.write_text("class ModItemIds {\n    /* MMM:item_keys */\n}\n", encoding="utf-8")
    history = []
    created = []
    for n in range(20):
        job = ArtifactJob(
            job_id=f"item_{n}.key_identifier",
            template_id="fabric/item/key_identifier",
            owner_module=f"item_{n}",
            target_path=relative,
            anchor="/* MMM:item_keys */",
            operation="JAVA_PATCH",
        )
        code = f"public static final int ITEM_{n} = {n};"
        materialization = materialize_java_patch(
            relative, job.anchor, code, base_dir=tmp_path,
        )
        receipt = _record(tmp_path, job, materialization, code, history=history)
        created.append((job, receipt))
    assert len(history) == 20
    assert all(f"ITEM_{n}" in path.read_text(encoding="utf-8") for n in range(20))
    assert created[0][1]["materialization"]["after_sha256"] != sha256(
        path.read_bytes()).hexdigest()
    for job, receipt in created:
        _verify(job, receipt, tmp_path)
    # Crucially exercise _restore_checkpoint's inline validator, the failing
    # call path in production (32), not just the outer graph's second pass.
    job, receipt = created[11]
    _restore_checkpoint(
        job, receipt, PortRegistry(),
        lambda row: _verify(job, row, tmp_path),
    )


def test_json_merges_survive_later_unrelated_language_keys(tmp_path):
    relative = "src/main/resources/assets/example/lang/en_us.json"
    job1 = ArtifactJob(
        job_id="first.lang_en", template_id="fabric/item/lang_en",
        owner_module="first", target_path=relative,
        operation="JSON_OBJECT_MERGE",
    )
    r1 = '{"item.example.first":"First"}'
    m1 = materialize_json_merge(relative, json.loads(r1), base_dir=tmp_path)
    receipt1 = _record(tmp_path, job1, m1, r1)
    job2 = ArtifactJob(
        job_id="second.lang_en", template_id="fabric/item/lang_en",
        owner_module="second", target_path=relative,
        operation="JSON_OBJECT_MERGE",
    )
    r2 = '{"item.example.second":"Second"}'
    m2 = materialize_json_merge(relative, json.loads(r2), base_dir=tmp_path)
    receipt2 = _record(tmp_path, job2, m2, r2)
    _verify(job1, receipt1, tmp_path)
    _verify(job2, receipt2, tmp_path)


def test_uncheckpointed_shared_file_modification_is_still_rejected(tmp_path):
    relative = "ModItemIds.java"
    target = tmp_path / relative
    target.write_text("class T { /* MMM:item_keys */ }", encoding="utf-8")
    job = ArtifactJob("first", "fabric/item/key_identifier", "first",
                      target_path=relative, operation="JAVA_PATCH")
    m = materialize_java_patch(relative, "/* MMM:item_keys */",
                               "int FIRST = 1;", base_dir=tmp_path)
    receipt = _record(tmp_path, job, m, "int FIRST = 1;", history=[])
    target.write_text(target.read_text(encoding="utf-8") + "// tampered\n",
                      encoding="utf-8")
    with pytest.raises(ArtifactGraphError, match="ARTIFACT_OUTPUT_HASH_DRIFT"):
        _verify(job, receipt, tmp_path)


def test_later_whole_file_replacement_cannot_certify_prior_java_patch(tmp_path):
    relative = "ModItemIds.java"
    target = tmp_path / relative
    target.write_text("class T { /* MMM:item_keys */ }", encoding="utf-8")
    job = ArtifactJob("first", "fabric/item/key_identifier", "first",
                      target_path=relative, operation="JAVA_PATCH")
    m = materialize_java_patch(relative, "/* MMM:item_keys */",
                               "int FIRST = 1;", base_dir=tmp_path)
    receipt = _record(tmp_path, job, m, "int FIRST = 1;", history=[])
    replacement = materialize_whole_file(
        relative, "class T { int FIRST = 1; }\n", base_dir=tmp_path,
    )
    _record(tmp_path, ArtifactJob("replacement", "test", "replacement",
                       target_path=relative, operation="REPLACE_FILE"),
            replacement, "class T { int FIRST = 1; }\n", history=[])
    with pytest.raises(ArtifactGraphError, match="ARTIFACT_OUTPUT_HASH_DRIFT"):
        _verify(job, receipt, tmp_path)


def test_retained_java_proof_must_match_same_jobs_durable_receipt(tmp_path):
    relative = "ModItemIds.java"
    target = tmp_path / relative
    target.write_text("class T { /* MMM:item_keys */ }", encoding="utf-8")
    job = ArtifactJob("first", "fabric/item/key_identifier", "first",
                      target_path=relative, operation="JAVA_PATCH")
    m = materialize_java_patch(relative, "/* MMM:item_keys */",
                               "int FIRST = 1;", base_dir=tmp_path)
    receipt = _record(tmp_path, job, m, "int FIRST = 1;", history=[])
    next_job = ArtifactJob("second", "fabric/item/key_identifier", "second",
                           target_path=relative, operation="JAVA_PATCH")
    m2 = materialize_java_patch(relative, "/* MMM:item_keys */",
                                "int SECOND = 2;", base_dir=tmp_path)
    _record(tmp_path, next_job, m2, "int SECOND = 2;",
            history=_read_record(tmp_path, "paths", relative)["java_patch_history"].copy())
    altered = {**receipt, "rendered_output": "int FORGED = 3;"}
    with pytest.raises(ArtifactGraphError, match="RETAINED_CONTRIBUTION_UNBOUND"):
        _verify(job, altered, tmp_path)
    _verify(job, receipt, tmp_path)


def test_json_prior_key_change_fails_even_if_new_hash_is_recorded(tmp_path):
    relative = "lang/en_us.json"
    j1 = ArtifactJob("first", "test/lang", "first", target_path=relative,
                     operation="JSON_OBJECT_MERGE")
    r1 = '{"item.first":"First"}'
    m1 = materialize_json_merge(relative, json.loads(r1), base_dir=tmp_path)
    receipt1 = _record(tmp_path, j1, m1, r1)
    # An unrelated replacement of the same key is NOT preserving a merge.
    replacement = materialize_whole_file(
        relative, '{"item.first":"Changed","item.second":"Second"}\n',
        base_dir=tmp_path,
    )
    _record(tmp_path,
            ArtifactJob("new", "test", "new", target_path=relative,
                        operation="REPLACE_FILE"),
            replacement, '{"item.first":"Changed"}')
    with pytest.raises(ArtifactGraphError, match="ARTIFACT_OUTPUT_HASH_DRIFT"):
        _verify(j1, receipt1, tmp_path)


def test_additive_json_array_resume_preserves_original_entries(tmp_path):
    relative = "data/example/tags/items/group.json"
    first = ArtifactJob(
        "tag.first", "test/tags", "first", target_path=relative,
        operation="JSON_ARRAY_MERGE",
    )
    before = '["example:first"]'
    mat1 = materialize_whole_file(relative, before + "\n", base_dir=tmp_path)
    receipt1 = _record(tmp_path, first, mat1, before)
    later = ArtifactJob(
        "tag.later", "test/tags", "later", target_path=relative,
        operation="JSON_ARRAY_MERGE",
    )
    content = '["example:first","example:later"]'
    mat2 = materialize_whole_file(relative, content + "\n", base_dir=tmp_path)
    receipt2 = _record(tmp_path, later, mat2, content)
    _verify(first, receipt1, tmp_path)
    _verify(later, receipt2, tmp_path)
    assert json.loads((tmp_path / relative).read_text(encoding="utf-8")) == [
        "example:first", "example:later",
    ]


def test_additive_json_array_rejects_deleted_entry(tmp_path):
    relative = "data/example/tags/items/group.json"
    first = ArtifactJob(
        "tag.first", "test/tags", "first", target_path=relative,
        operation="JSON_ARRAY_MERGE",
    )
    before = '["example:first"]'
    mat1 = materialize_whole_file(relative, before + "\n", base_dir=tmp_path)
    receipt1 = _record(tmp_path, first, mat1, before)
    later = ArtifactJob(
        "tag.later", "test/tags", "later", target_path=relative,
        operation="JSON_ARRAY_MERGE",
    )
    replacement = '["example:other"]'
    mat2 = materialize_whole_file(relative, replacement + "\n", base_dir=tmp_path)
    _record(tmp_path, later, mat2, replacement)
    with pytest.raises(ArtifactGraphError, match="ARTIFACT_OUTPUT_HASH_DRIFT"):
        _verify(first, receipt1, tmp_path)
