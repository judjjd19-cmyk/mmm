"""Source-work graph never confuses compilation with real gameplay execution."""
import pytest

from minecraft_mod_ai.feature_source_work_graph import (
    build_source_work_graph,
    materialize_source_work_evidence,
)
from minecraft_mod_ai.source_runtime_values import runtime_value_method


def _graph():
    behavior = {
        "behavior_id": "b1", "intent": "Use authored data",
        "trigger": "World changes", "effects": "Update world",
        "runtime_state_reads": ["authored_table"],
    }
    graph = build_source_work_graph(
        [behavior], producer_obligations=[{
            "behavior_id": "b1", "name": "authored_table",
            "reason": "no_inspected_semantic_source",
        }], inspected_hooks=[{"event_id": "example.Events#ON_TICK"}],
    )
    proof = {
        "schema": "mmm/source-runtime-value-materialization-v1",
        "source_sha256": "a" * 64,
        "producers": [{
            "behavior_id": "b1", "source_name": "authored_table",
            "method": runtime_value_method("b1", "authored_table"),
            "type": "java.util.Map", "status": "source_materialized",
            "runtime_verified": False,
        }],
        "required_manifest": {"b1": ["authored_table"]},
        "compilation_verified": True, "runtime_verified": False,
    }
    return graph, proof


def test_source_producer_materialization_never_certifies_runtime():
    graph, proof = _graph()
    actual = materialize_source_work_evidence(
        graph, proof, source_sha256="a" * 64)
    producer = next(x for x in actual["tasks"]
                    if x["kind"] == "runtime_producer")
    compile_task = next(x for x in actual["tasks"]
                        if x["kind"] == "target_compile")
    runtime_task = next(x for x in actual["tasks"]
                        if x["kind"] == "runtime_playtest")
    assert producer["status"] == "source_materialized"
    assert compile_task["status"] == "source_compiled"
    assert runtime_task["status"] == "pending"
    assert actual["completion_verified"] is False
    assert actual["runtime_verified"] is False
    assert actual["unverified_obligations"] >= 1
    # Projection never upgrades or mutates the immutable original work plan.
    assert graph["tasks"][1]["status"] == "pending"


@pytest.mark.parametrize("corrupt", [
    lambda p: {**p, "source_sha256": "b" * 64},
    lambda p: {**p, "runtime_verified": True},
    lambda p: {**p, "compilation_verified": False},
    lambda p: {**p, "producers": []},
    lambda p: {**p, "producers": [{
        **p["producers"][0], "method": "produceRuntimeWrong"}]},
])
def test_producer_dag_fails_closed_on_missing_or_forged_compiler_evidence(corrupt):
    graph, proof = _graph()
    with pytest.raises(ValueError, match="FEATURE_WORK_"):
        materialize_source_work_evidence(
            graph, corrupt(proof), source_sha256="a" * 64)


def test_missing_manifest_cannot_erase_planned_producer():
    graph, proof = _graph()
    for manifest in (None, {"b1": []}):
        with pytest.raises(ValueError, match="FEATURE_WORK_SOURCE_PRODUCER_"):
            materialize_source_work_evidence(
                graph, {**proof, "required_manifest": manifest, "producers": []},
                source_sha256="a" * 64)


def test_selected_callback_input_needs_no_new_producer_receipt():
    from minecraft_mod_ai.feature_source_work_graph import bind_available_callback_inputs, runtime_observer_methods
    graph, proof = _graph()
    amended = bind_available_callback_inputs(
        graph, "b1", ["authored_table"], event_id="example.Events#ON_TICK")
    assert runtime_observer_methods(amended, "b1") == []
    assert len(runtime_observer_methods(graph, "b1")) == 1
    actual = materialize_source_work_evidence(
        amended, {**proof, "required_manifest": {"b1": []}, "producers": []},
        source_sha256="a" * 64)
    assert next(row for row in actual["tasks"] if row["kind"] == "runtime_producer")["status"] == "inspected_input_bound"
    assert actual["runtime_verified"] is False
