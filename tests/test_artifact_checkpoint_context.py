from dataclasses import replace
from hashlib import sha256

import pytest

from minecraft_mod_ai.artifact_expansion import expand_facts_to_jobs
from minecraft_mod_ai.artifact_graph_executor import execute_artifact_graph
from minecraft_mod_ai.artifact_materializer import ensure_artifact_scaffolding
from minecraft_mod_ai.host_version_catalog import host_target
from minecraft_mod_ai.prompt_fact_types import FactType, PromptFact


def _item_graph(root):
    resolved = host_target("26.2").version_context
    ensure_artifact_scaffolding(root, mod_id="demo", package_name="org.demo")
    jobs = expand_facts_to_jobs(
        [PromptFact(fact_id=name, fact_type=FactType.ITEM_EXISTS, subject=name)
         for name in ("first_item", "second_item")],
        mod_id="demo",
        package_name="org.demo",
        version_context=resolved,
    )
    return jobs, {
        "resolved_version_context": resolved.to_dict(),
        "project_root": root,
        "base_dir": root,
    }


def test_replays_template_producers_in_a_shard_with_different_execution_context(tmp_path):
    jobs, context = _item_graph(tmp_path)
    first = execute_artifact_graph(jobs, context=context, base_dir=tmp_path)
    before = {p: p.read_bytes() for p in (tmp_path / "src").rglob("*") if p.is_file()}
    required = [job for job in jobs if job.owner_module == jobs[0].owner_module]
    assert 1 < len(required) < len(jobs)
    rich_context = {
        **context,
        "java_classpath": [str(tmp_path / "target-dependencies.jar")],
        "classpath_sides": {str(tmp_path / "target-dependencies.jar"): "CLIENT"},
        "canonical_inputs": {required[0].job_id: {"unused": True}},
        "scheduler_metadata": {"shard": "client"},
    }

    for invocation in (rich_context, context):
        second = execute_artifact_graph(
            [replace(job) for job in reversed(required)], context=invocation, base_dir=tmp_path,
        )
        assert all(row["reuse"] == "VERIFIED_CHECKPOINT" for row in second["receipts"])
        assert second["ports"] == {name: first["ports"][name] for name in second["ports"]}
        assert all(path.read_bytes() == contents for path, contents in before.items())


def test_replay_rejects_changed_approved_definition_and_target_bytes(tmp_path):
    jobs, context = _item_graph(tmp_path)
    job = jobs[0]
    assert not job.requires
    execute_artifact_graph([job], context=context, base_dir=tmp_path)
    target = tmp_path / job.target_path
    before = target.read_bytes()
    with pytest.raises(ValueError, match="ARTIFACT_ADAPT_REQUIRED"):
        execute_artifact_graph(
            [replace(job, deterministic_inputs={**job.deterministic_inputs, "registry_path": "replacement"})],
            context=context, base_dir=tmp_path,
        )
    assert target.read_bytes() == before
    target.write_bytes(before + b"\n// unverified external change\n")
    with pytest.raises(ValueError, match="ARTIFACT_CHECKPOINT_TARGET_DRIFT"):
        execute_artifact_graph([replace(job)], context=context, base_dir=tmp_path)


def _legacy_checkpoint(root, job, context, *, materialized_sources=None):
    from minecraft_mod_ai.artifact_job_checkpoint import _read_record, _write_record, digest
    from minecraft_mod_ai.task_template_catalog import load_template

    target = job.target_path or job.deterministic_inputs["_canonical_inputs"]["event_callback_input"]["target_path"]
    latest = _read_record(root, "paths", target)
    current = latest["job_checkpoint"]
    definition = job.to_dict()
    for field in ("status", "validation_receipts", "rendered_output"):
        del definition[field]
    template = load_template(job.template_id or job.canonical_leaf)
    approved = {"job": definition, "template": template, "context": context}
    legacy = {
        **current,
        "approved_input_hash": digest(approved),
        "materialized_source_hashes": materialized_sources or {},
        "input_hash": digest({
            **approved,
            "dependency_hashes": current["dependency_hashes"],
            "materialized_source_hashes": materialized_sources or {},
        }),
    }
    del legacy["input_schema"]
    _write_record(root, "paths", target, {**latest, "job_checkpoint": legacy})
    _write_record(root, "jobs", job.job_id, legacy)


def test_legacy_template_checkpoint_upgrades_in_mixed_shard(tmp_path):
    from minecraft_mod_ai.artifact_job_checkpoint import _read_job_record

    jobs, context = _item_graph(tmp_path)
    job = jobs[0]
    execute_artifact_graph([job], context=context, base_dir=tmp_path)
    _legacy_checkpoint(tmp_path, job, {**context, "_artifact_java_source_ports": {}})
    target = tmp_path / job.target_path
    before = target.read_bytes()

    replay = execute_artifact_graph(
        [replace(job)], context={**context, "java_classpath": [str(tmp_path / "build/target.jar")]},
        base_dir=tmp_path,
    )
    assert replay["receipts"][0]["reuse"] == "VERIFIED_CHECKPOINT"
    assert target.read_bytes() == before
    assert _read_job_record(tmp_path, job.job_id)["input_schema"] == "mmm/artifact-job-input-v2"


def test_generator_resume_revalidates_classpath_and_binds_compiler_companions(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from minecraft_mod_ai.artifact_expansion import _canonical_candidate_inputs
    from minecraft_mod_ai.artifact_job import ArtifactJob
    from minecraft_mod_ai.artifact_job_checkpoint import execute_checkpointed_job
    from minecraft_mod_ai.artifact_ports import PortRegistry
    from minecraft_mod_ai.implementation_identity import ExecutorType

    resolved = host_target("26.2").version_context
    leaf = "minecraft/event/callback"
    inputs = _canonical_candidate_inputs(
        SimpleNamespace(source_clause="Handle a callback", display_name="Callback",
                        fact_type=SimpleNamespace(value="event_exists")),
        canonical_leaf=leaf, mod_id="demo", package_name="org.demo", package_path="org/demo",
        subject="callback", minecraft_version=resolved.minecraft, context_id=resolved.context_id,
    )
    job = ArtifactJob(
        job_id="callback", template_id="", owner_module="callback", executor_type=ExecutorType.PYTHON_GENERATOR,
        canonical_leaf=leaf, implementation_id=f"python_generator:{leaf}", context_id=resolved.context_id,
        deterministic_inputs={"_canonical_inputs": inputs},
    )
    target = tmp_path / inputs["event_callback_input"]["target_path"]
    target.parent.mkdir(parents=True)
    companion = "src/main/java/org/demo/Companion.java"
    helper = tmp_path / companion
    helper.write_text("package org.demo; class Companion {}", encoding="utf-8")
    dependency = tmp_path / "dependency.jar"
    dependency.write_bytes(b"first classpath")
    context = {"resolved_version_context": resolved.to_dict(), "java_classpath": [str(dependency)]}
    author_calls = []
    validation_calls = []

    def execute(job, **_kwargs):
        author_calls.append(job.job_id)
        source = "package org.demo.generated; public class CallbackHandler {}"
        target.write_text(source, encoding="utf-8")
        return {
            "status": "PASS", "context_id": resolved.context_id, "rendered_output": source,
            "ports_published": {},
            "materialization": {"path": str(target), "operation": "whole_file",
                                "after_sha256": sha256(target.read_bytes()).hexdigest()},
            "validations": [{"validator": "materialized_prerequisite_source", "sources": [
                {"path": companion, "sha256": sha256(helper.read_bytes()).hexdigest()},
            ]}],
        }

    def validate(_source, *, classpath, **_kwargs):
        validation_calls.append(classpath)
        return {"validator": "client_side_only", "status": "PASS"}

    monkeypatch.setattr("minecraft_mod_ai.integrity_validators.validate_side", validate)

    def run():
        return execute_checkpointed_job(replace(job), context=context, router=None,
                                        registry=PortRegistry(), base_dir=tmp_path, execute=execute)

    assert run()["status"] == "PASS"
    _legacy_checkpoint(tmp_path, job, context)
    assert run()["reuse"] == "VERIFIED_CHECKPOINT"
    dependency.write_bytes(b"compiled classpath updated")
    assert run()["reuse"] == "VERIFIED_CHECKPOINT"
    assert author_calls == [job.job_id]
    assert validation_calls == [[str(dependency)], [str(dependency)]]
    helper.write_text("package org.demo; class Companion { int revised; }", encoding="utf-8")
    with pytest.raises(ValueError, match="ARTIFACT_PREREQUISITE_REFRESH_UNVERIFIED"):
        run()
    assert author_calls == [job.job_id]


def test_reused_host_rendered_java_resolves_qualified_companions_on_classpath_refresh(tmp_path):
    """Deferred deterministic host Java checkpoints discover qualified companions during validation refresh."""
    from minecraft_mod_ai.artifact_job_checkpoint import _reused_java_source_context

    mod_blocks = tmp_path / "src/main/java/org/demo/registry/ModBlocks.java"
    mod_blocks.parent.mkdir(parents=True)
    mod_blocks.write_text("package org.demo.registry; public final class ModBlocks { public static void initialize() {} }\n", encoding="utf-8")
    source = (
        "package org.demo.generated;\n"
        "public final class DeviceRegistry {\n"
        "    public void onInitialize() { org.demo.registry.ModBlocks.initialize(); }\n"
        "}\n"
    )
    target = "src/main/java/org/demo/generated/DeviceRegistry.java"
    host_context = _reused_java_source_context(source, {"target_path": target, "slots": []}, tmp_path, {})
    assert [row["path"] for row in host_context] == ["src/main/java/org/demo/registry/ModBlocks.java"]
    model_context = _reused_java_source_context(source, {"target_path": target, "slots": [{"name": "body"}]}, tmp_path, {})
    assert model_context == ()
