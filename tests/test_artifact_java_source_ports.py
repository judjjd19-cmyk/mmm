"""The Java dependency index follows the generator's optional publication contract."""
from __future__ import annotations

import pytest

from minecraft_mod_ai.artifact_graph_executor import (
    ArtifactGraphError, _declared_java_source_ports, execute_artifact_graph,
)
from minecraft_mod_ai.artifact_job import ArtifactJob
from minecraft_mod_ai.implementation_identity import ExecutorType


def _callback(produces=(), *, job_id="feature.callback",
              target="src/main/java/example/Feature.java", required=(),
              leaf_id="minecraft/event/callback"):
    import json
    return ArtifactJob(
        job_id=job_id, template_id="", owner_module=job_id,
        executor_type=ExecutorType.PYTHON_GENERATOR,
        canonical_leaf="minecraft/event/callback", produces=produces,
        deterministic_inputs={"_canonical_inputs": {
            "event_identity": job_id,
            "event_callback_input": {
                "leaf_id": leaf_id, "language": "java",
                "operation": "CREATE_FILE", "target_path": target,
                "bindings": {"required_content_source_paths_json": json.dumps(list(required))},
            },
        }},
    )


def test_unpublished_java_job_has_no_dependency_ports():
    assert _declared_java_source_ports([_callback()]) == {}


def test_published_java_port_uses_manifest_output_type_and_order():
    assert _declared_java_source_ports([
        _callback(("feature.receipt", "feature.source")),
    ]) == {"feature.source": "src/main/java/example/Feature.java"}


@pytest.mark.parametrize("ports", [("source",), ("receipt", "source", "extra")])
def test_partial_output_publication_is_rejected_before_generation(ports):
    with pytest.raises(ArtifactGraphError, match="ARTIFACT_GENERATOR_OUTPUT_PORT_ARITY.*feature.callback"):
        _declared_java_source_ports([_callback(ports)])


def test_graph_runs_unpublished_java_job_instead_of_failing_in_dependency_index(monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.resolved_version_context.execution_context",
        lambda _context, _job: None,
    )
    executed = []

    def generate(job, **kwargs):
        executed.append(job.job_id)
        assert kwargs["context"]["_artifact_java_source_ports"] == {}
        return {"status": "PASS"}

    monkeypatch.setattr("minecraft_mod_ai.artifact_graph_executor._execute_one", generate)
    result = execute_artifact_graph([_callback()])
    assert result["status"] == "PASS"
    assert result["completed_jobs"] == executed == ["feature.callback"]


@pytest.mark.parametrize("parallel", [False, True])
@pytest.mark.parametrize("publishes", [False, True])
def test_graph_rejects_wrong_canonical_spec_before_generation(monkeypatch, parallel, publishes):
    monkeypatch.setattr("minecraft_mod_ai.resolved_version_context.execution_context",
                        lambda _context, _job: None)
    def forbidden(*args, **kwargs):
        pytest.fail("invalid graph must not dispatch generation")
    monkeypatch.setattr("minecraft_mod_ai.artifact_graph_executor._execute_one", forbidden)
    jobs = [_callback(("receipt", "source") if publishes else (),
                      leaf_id="minecraft/event/other")]
    if parallel:
        jobs.append(_callback(job_id="other", target="src/main/java/example/Other.java"))
    with pytest.raises(ArtifactGraphError, match="CANONICAL_GENERATOR_SPEC_LEAF_MISMATCH"):
        execute_artifact_graph(jobs)


def test_unpublished_job_required_source_self_cycle_is_rejected(monkeypatch):
    monkeypatch.setattr("minecraft_mod_ai.resolved_version_context.execution_context",
                        lambda _context, _job: None)
    def forbidden(*args, **kwargs):
        pytest.fail("self-dependent graph must not dispatch generation")
    monkeypatch.setattr("minecraft_mod_ai.artifact_graph_executor._execute_one", forbidden)
    target = "src/main/java/example/Feature.java"
    with pytest.raises(ArtifactGraphError, match="SOURCE_RECOVERY_SELF_DEPENDENCY"):
        execute_artifact_graph([_callback(target=target, required=[target])])


def test_unpublished_job_is_real_path_producer_without_port_publication():
    from minecraft_mod_ai.generation_source_recovery import approved_source_job_edges
    target = "src/main/java/example/Producer.java"
    producer = _callback(job_id="producer", target=target)
    consumer = _callback(job_id="consumer", required=[target])
    assert _declared_java_source_ports([producer, consumer]) == {}
    assert approved_source_job_edges([consumer, producer]) == {
        "producer": set(), "consumer": {"producer"},
    }
