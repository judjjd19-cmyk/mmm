"""Regression for selected-callback runtime producer ownership.

Tests avoid a feature-specific request vocabulary: missing semantic values
must remain executable source obligations across event selection and dispatch.
"""

import pytest

from minecraft_mod_ai.feature_source_work_graph import (
    build_source_work_graph,
    require_selected_callback_runtime_producers,
    runtime_observer_methods,
)
from minecraft_mod_ai.host_callback_dispatch import render_callback_dispatch
from minecraft_mod_ai.host_rule_source_plan import RuntimeSourcePlanner
from minecraft_mod_ai.host_source_callback_values import (
    partition_callback_runtime_reads,
)


def _fixture():
    owner = "example.CallbackWorld"
    symbols = {
        owner: {"kind": "CLASS", "owner": owner, "access": 1},
        "time": {"kind": "METHOD", "owner": owner, "name": "getWorldTime",
                 "access": 1, "parameters": [], "return_type": "long"},
    }
    event = {"event_id": "world_event", "parameters": [owner], "return_type": "void"}
    behavior = {"behavior_id": "feature", "intent": "Maintain world state",
                "trigger": "World changes", "effects": "Apply change",
                "runtime_state_reads": ["world_time", "configured_rules", "authored_catalog"]}
    graph = build_source_work_graph(
        [behavior], producer_obligations=[], inspected_hooks=[event],
    )
    return symbols, event, behavior, graph


def test_unbound_values_become_distinct_ordered_jobs_after_callback_selection():
    symbols, event, behavior, graph = _fixture()
    available, missing = partition_callback_runtime_reads(
        RuntimeSourcePlanner(symbols), event, behavior,
        [{"name": "world", "type": event["parameters"][0]}], {},
    )
    assert available == ["world_time"]
    assert missing == ["configured_rules", "authored_catalog"]
    updated = require_selected_callback_runtime_producers(
        graph, behavior["behavior_id"], missing,
    )
    slots = runtime_observer_methods(updated, behavior["behavior_id"])
    assert {slot["source_name"] for slot in slots} == set(missing)
    assert len({slot["task_id"] for slot in slots}) == len(missing)
    by_id = {row["task_id"]: row for row in updated["tasks"]}
    order = {row["task_id"]: n for n, row in enumerate(updated["tasks"])}
    effect = next(row for row in updated["tasks"] if row["kind"] == "gameplay_effect")
    for slot in slots:
        assert order[slot["task_id"]] < order[effect["task_id"]]
        assert slot["task_id"] in effect["depends_on"]
        assert by_id[slot["task_id"]]["status"] == "pending"
    assert require_selected_callback_runtime_producers(
        updated, behavior["behavior_id"], missing,
    )["tasks"] == updated["tasks"]


def test_stale_verified_observer_cannot_bypass_new_event_receiver():
    _symbols, _event, behavior, graph = _fixture()
    updated = require_selected_callback_runtime_producers(
        graph, behavior["behavior_id"], ["configured_rules"])
    next(row for row in updated["tasks"]
         if row["kind"] == "runtime_producer")["status"] = "verified"
    with pytest.raises(ValueError, match="VERIFIED_PRODUCER_UNREACHABLE"):
        require_selected_callback_runtime_producers(
            updated, behavior["behavior_id"], ["configured_rules"])


def test_observer_compiles_as_predicate_on_exact_event_arguments():
    source = render_callback_dispatch(
        "matches", "apply", "world, resolvedValue",
        {"unhandled": "false", "handled": "true"},
        observers=("observeRuntimea1", "observeRuntimeb2"),
        observer_arguments="world",
    )
    assert "this.matches(world, resolvedValue)" in source
    assert "this.observeRuntimea1(world)" in source
    assert "this.observeRuntimeb2(world)" in source
    assert "this.observeRuntimea1(world, resolvedValue)" not in source
    assert source.index("observeRuntimeb2") < source.index("this.apply(")
    assert "return false;" in source


def test_no_source_owned_graph_does_not_admit_unmaterialized_runtime_read():
    from minecraft_mod_ai.host_rule_provenance import RuleMissingRuntimeProducer
    from minecraft_mod_ai.host_source_callback_values import compile_callback_values

    symbols, event, behavior, _graph = _fixture()
    class NoModelRouter:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("Do not ask the model to invent an observer")
    with pytest.raises(RuleMissingRuntimeProducer) as exc:
        compile_callback_values(
            NoModelRouter(), RuntimeSourcePlanner(symbols), event, behavior,
            [{"type": event["parameters"][0], "name": "world"}], {},
            owner="example.Generated", path="src/main/java/example/Generated.java",
        )
    assert {row["name"] for row in exc.value.missing} == {
        "configured_rules", "authored_catalog",
    }


def test_explicit_ui_inputs_are_distinct_from_server_observations():
    from minecraft_mod_ai.host_source_callback_values import callback_runtime_paths
    actor = "example.Actor"
    symbols = {actor:{"kind":"CLASS","owner":actor,"access":1},
               "checked":{"kind":"METHOD","owner":actor,"name":"getBalance",
                          "return_type":"long","parameters":[],"access":1}}
    planner = RuntimeSourcePlanner(symbols)
    event = {"provenance":"host_source_ui_action","parameters":[actor,"long","int","int"],
             "inputs":[{"name":"balance","label":"Balance"},
                       {"name":"amount","label":"Amount"},
                       {"name":"other","label":"Amount"}]}
    params = [{"type":kind,"name":"arg"+str(i)} for i,kind in enumerate(event["parameters"])]
    behavior = {"runtime_state_reads":["balance","amount"],"runtime_state_writes":[]}
    pin = {"balance":{"binding":"world_state","verified_symbol_ref":"checked"}}
    assert callback_runtime_paths(planner,event,behavior,"balance",params,pin)[0]["symbol_refs"]==["checked"]
    live = {"balance":{"binding":"world_state","semantic_status":"host_native_runtime_owner"}}
    assert callback_runtime_paths(planner,event,behavior,"balance",params,live)[0]["input_index"]==0
    assert callback_runtime_paths(planner,event,behavior,"amount",params,{})[0]["input_index"]==2
    event["inputs"][1]["name"]="first"
    assert callback_runtime_paths(planner,event,behavior,"amount",params,{})==[]
    assert callback_runtime_paths(planner,event,behavior,"int",params,{})==[]
