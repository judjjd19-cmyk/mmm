"""Regression gates for missing source-owned runtime observations."""
import json

import pytest

from minecraft_mod_ai.feature_source_work_graph import (
    build_source_work_graph,
    require_runtime_observers,
)
from minecraft_mod_ai.host_rule_provenance import RuleMissingRuntimeProducer


def _graph():
    return build_source_work_graph(
        [{"behavior_id": "season", "trigger": "When a day begins",
          "runtime_state_reads": ["clock", "calendar", "crop_rules"]}],
        producer_obligations=[
            {"behavior_id": "season", "name": "calendar",
             "reason": "no_inspected_semantic_source"},
            {"behavior_id": "season", "name": "crop_rules",
             "reason": "no_inspected_semantic_source"},
        ],
        inspected_hooks=[{"event_id": "real#SERVER_TICK"}],
    )


def test_missing_read_handoff_requires_producer_jobs_and_preserves_order():
    behavior = {"behavior_id": "season",
                "runtime_state_reads": ["clock", "crop_rules", "calendar"]}
    missing = [{"name": "calendar", "reason": "no_inspected_semantic_source"},
               {"name": "crop_rules", "reason": "no_inspected_semantic_source"}]
    slots = require_runtime_observers(_graph(), behavior, missing)
    assert [row["source_name"] for row in slots] == ["crop_rules", "calendar"]
    assert len({row["name"] for row in slots}) == 2
    assert all(row["task_id"].startswith("runtime_producer:") for row in slots)


@pytest.mark.parametrize("missing", [
    [{"name": "unowned", "reason": "no_inspected_semantic_source"}],
    [{"name": "clock", "reason": "no_inspected_semantic_source"}],
    [{"name": "calendar", "reason": "no_single_callback_supplies_required_sources"}],
])
def test_unbacked_or_different_failures_keep_strict_provenance_gate(missing):
    with pytest.raises(RuleMissingRuntimeProducer):
        require_runtime_observers(
            _graph(),
            {"behavior_id": "season", "runtime_state_reads":
             ["clock", "calendar", "crop_rules", "unowned"]},
            missing,
        )


def test_unrelated_behavior_cannot_borrow_source_observer():
    with pytest.raises(RuleMissingRuntimeProducer):
        require_runtime_observers(
            _graph(),
            {"behavior_id": "other", "runtime_state_reads": ["calendar"]},
            [{"name": "calendar", "reason": "no_inspected_semantic_source"}],
        )


def test_first_pass_materializes_source_values_before_authoring_consumers(monkeypatch, tmp_path):
    from test_host_rule_feature import TICKS, compile_run, index

    from minecraft_mod_ai.first_pass_java_source import compose_first_pass_java
    from minecraft_mod_ai.host_fabric_callback_abi import callback_interfaces

    behavior = {"behavior_id": "b1", "intent": "Apply the configured threshold",
                "trigger": "When game time reaches the threshold",
                "effects": "Update the world using the configured value",
                "runtime_state_reads": ["game_time", "threshold_table"],
                "event_binding": TICKS + "#END_LEVEL_TICK"}
    symbols = index()
    graph = build_source_work_graph([behavior], producer_obligations=[{
        "behavior_id": "b1", "name": "threshold_table", "reason": "no_inspected_semantic_source",
    }], inspected_hooks=callback_interfaces(symbols))
    state = {}
    context = {"authoring_contract": {}, "symbols": symbols, "host_source_owned": True,
               "source_owned_work_graph": graph, "incremental_state": state}
    spec = {"language": "java", "target_path": "src/main/java/example/Bridge.java", "side": "COMMON",
            "requirement": "Use the configured threshold table",
            "bindings": {"package_name": "example", "class_name": "Bridge", "request_feature_entrypoint": True}}

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            if data_name.startswith("runtime_value_kind_"):
                return {"source_kind": "authored_configuration"}
            if data_name.startswith("runtime_value_config_"):
                return {"json_value": '{"limit": 7}'}
            raise AssertionError(data_name)

        def generate_java_source(self, *args, **kwargs):
            raise AssertionError("Runtime producers must use source data, not Java member completions")

    def consumers(_router, messages, *, frame, predicate, **kwargs):
        task = json.loads(messages[-1]["content"])
        rows = {row["observation"]: row for row in task["bound_runtime_values"]}
        assert rows["game_time"]["type"] == "long"
        data = rows["threshold_table"]
        assert data["type"] == "java.util.Map" and data["key_types"] == {"limit": "long"}
        condition = f'return ((Number){data["name"]}.get("limit")).longValue() == {rows["game_time"]["name"]};'
        effect = "serverLevel.effects++; return true;"
        return frame["prefix"] + (condition if predicate else effect) + frame["suffix"]

    monkeypatch.setattr("minecraft_mod_ai.host_callback_body.author_indexed_callback_body", consumers)
    source = compose_first_pass_java(Router(), spec, [], construction_context=context, behaviors=[behavior])
    assert 'java.util.Map.entry("limit", 7L)' in source
    assert "this.produceRuntime" in source
    assert state["required_runtime_value_producers"] == {"b1": ["threshold_table"]}
    compile_run(tmp_path, source, """
        var world = new ServerLevel();
        tick(world, 6L); check(world.effects == 0);
        tick(world, 7L); check(world.effects == 1);
        tick(world, 7L); check(world.effects == 1);
        tick(world, 8L); check(world.effects == 1);
    """)
