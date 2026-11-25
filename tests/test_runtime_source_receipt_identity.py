"""A hash-valid DAG result must not become another task's source evidence."""
from copy import deepcopy
import pytest

from minecraft_mod_ai.runtime_source_scheduler import (
    SourceWorkExecutionBlocked,
    execute_source_work_dag,
)


def _graph():
    return {
        "schema_version": "mmm/runtime-source-work-v1",
        "source_name": "requested_runtime_source",
        "tasks": [{"id": "a", "kind": "occurrence_hook", "depends_on": []}],
    }


def _receipt():
    return execute_source_work_dag(
        _graph(), {"occurrence_hook": lambda task, previous: {"actual": 1}},
    )["receipts"]


@pytest.mark.parametrize("field,wrong", [
    ("task_id", "another_job"),
    ("kind", "runtime_producer"),
    ("status", "source_materialized"),
])
def test_replay_never_accepts_a_different_kind_or_task(field, wrong):
    prior = deepcopy(_receipt())
    prior["a"][field] = wrong
    def unavailable(*args):
        raise SourceWorkExecutionBlocked("a", "REPLAY_SOURCE_RECEIPT_INVALID")
    with pytest.raises(SourceWorkExecutionBlocked):
        execute_source_work_dag(
            _graph(), {"occurrence_hook": unavailable}, accepted=prior)


@pytest.mark.parametrize("field,wrong", [
    ("runtime_verified", True),
    ("result_sha256", "forged"),
])
def test_replay_invalid_proof_hash_or_runtime_assertion_blocks(field, wrong):
    prior = deepcopy(_receipt())
    prior["a"][field] = wrong
    def unavailable(*args):
        raise SourceWorkExecutionBlocked("a", "REPLAY_SOURCE_RECEIPT_INVALID")
    with pytest.raises(SourceWorkExecutionBlocked):
        execute_source_work_dag(
            _graph(), {"occurrence_hook": unavailable}, accepted=prior)


def test_valid_source_receipt_replays_without_an_executor():
    prior = _receipt()
    replay = execute_source_work_dag(_graph(), {}, accepted=prior)
    assert replay["receipts"] == prior


def test_empty_non_mapping_receipt_is_rejected_not_implicitly_reset():
    with pytest.raises(ValueError, match="SOURCE_WORK_ACCEPTED_RECEIPTS_INVALID"):
        execute_source_work_dag(_graph(), {}, accepted=[])


@pytest.mark.parametrize("problem", ["late_dependency", "unknown_checkpoint", "duplicate_dependency"])
def test_invalid_work_graph_is_rejected_before_any_executor_runs(problem):
    graph = _graph()
    graph["tasks"].append({"id": "b", "kind": "runtime_producer", "depends_on": ["a"]})
    accepted = {}
    if problem == "late_dependency":
        graph["tasks"][-1]["depends_on"] = ["missing"]
    elif problem == "duplicate_dependency":
        graph["tasks"][-1]["depends_on"] = ["a", "a"]
    else:
        accepted["unknown"] = {}
    calls = []
    def handler(task, previous):
        calls.append(task)
        return {"actual": 1}
    with pytest.raises(ValueError):
        execute_source_work_dag(graph, {"occurrence_hook": handler,
                                        "runtime_producer": handler}, accepted=accepted)
    assert calls == []


def test_hash_valid_terminal_only_graph_cannot_discharge_runtime_source():
    from minecraft_mod_ai.runtime_source_scheduler import verify_runtime_source_execution_receipt
    graph = {
        "schema_version": "mmm/runtime-source-work-v1",
        "behavior_id": "b", "source_name": "live_value", "runtime_verified": False,
        "tasks": [{"id": "detached", "kind": "runtime_consumer", "depends_on": []}],
    }
    result = {"expression": "someValue()", "java_type": "long",
              "source_symbol_refs": ["some#value"],
              "provenance": "host_composed_inspected_source_unverified"}
    receipt = execute_source_work_dag(graph, {"runtime_consumer": lambda *_: result})
    with pytest.raises(ValueError, match="SOURCE_WORK_EXECUTION_GRAPH_DRIFT"):
        verify_runtime_source_execution_receipt({**result, "source_work_receipt": receipt},
                                                behavior_id="b", source_name="live_value")
