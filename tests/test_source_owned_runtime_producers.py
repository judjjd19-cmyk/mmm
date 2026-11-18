"""Regression gates for missing source-owned runtime observations."""
import json
import hashlib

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


def test_first_pass_materializes_source_values_before_authoring_consumers(tmp_path):
    from test_host_rule_feature import TICKS, compile_run, index

    from minecraft_mod_ai.first_pass_java_source import compose_first_pass_java
    from minecraft_mod_ai.host_fabric_callback_abi import callback_interfaces

    behavior = {"behavior_id": "b1", "requirement_id": "source-req",
                "intent": "Apply the configured threshold",
                "trigger": "When game time reaches the threshold",
                "effects": "Store the label from the configured catalog",
                "runtime_state_reads": ["game_time", "threshold_table", "label_catalog"],
                "state_writes": ["label"],
                "event_binding": TICKS + "#END_LEVEL_TICK"}
    symbols = index()
    graph = build_source_work_graph([behavior], producer_obligations=[{
        "behavior_id": "b1", "name": "threshold_table", "reason": "no_inspected_semantic_source",
    }], inspected_hooks=callback_interfaces(symbols))
    state = {}
    state_access = [{"owner": "example.AuthoredStateModel", "methods": [{
        "name": "writeState_label", "signature": "public static void writeState_label(String value);",
    }]}]
    context = {"authoring_contract": {}, "symbols": symbols, "host_source_owned": True,
               "source_owned_work_graph": graph, "incremental_state": state, "host_state_access": state_access}
    # The content stage has already made two explicit, checksum-bound data
    # decisions. The implementation stage must reuse them, never ask 9B to
    # invent a new table or catalog while writing a callback.
    def source_entry(name, value, index):
        payload = json.dumps(value, ensure_ascii=False, allow_nan=False,
                             separators=(",", ":"))
        return {"record_ref": f"resources_and_ui.data_resources[{index}]",
                "record": {"source_requirement_id": "source-req",
                           "source_value_name": name, "source_value": value,
                           "source_value_origin": "accepted_design_value",
                           "source_value_sha256": hashlib.sha256(
                               payload.encode("utf-8")).hexdigest()}}
    resources = [
        source_entry("threshold_table", {"limit": 7}, 0),
        source_entry("label_catalog", ["selected"], 1),
    ]
    spec = {"language": "java", "target_path": "src/main/java/example/Bridge.java", "side": "COMMON",
            "requirement": "Use the configured threshold table",
            "bindings": {"package_name": "example", "class_name": "Bridge",
                         "request_feature_entrypoint": True,
                         "source_platform_records_json": json.dumps(resources)}}

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            task = json.loads(messages[-1]["content"])
            if data_name.startswith(("runtime_value_kind_", "runtime_value_format_",
                                     "runtime_value_config_paged_")):
                raise AssertionError("accepted source values must not be regenerated")
            if data_name.startswith("source_sampled_activation_"):
                return {"activation": "on_rising_edge"}
            if "_predicate_" in data_name:
                runtime = {row["observation"]: row for row in task["runtime_values"]}
                time = next(key for key, (_, expression) in task["numeric_sources"].items()
                            if expression == runtime["game_time"]["name"])
                return {"map_id": runtime["threshold_table"]["name"], "key": "limit",
                        "operator": "==", "right_id": time}
            if "_required_state_label_" in data_name:
                source_id, = task["verified_value_sources"]
                return {"source_id": source_id}
            raise AssertionError(data_name)

        def generate_java_source(self, *args, **kwargs):
            raise AssertionError("Runtime producers must use source data, not Java member completions")

    source = compose_first_pass_java(Router(), spec, [], construction_context=context, behaviors=[behavior])
    assert 'java.util.Map.entry("limit", 7L)' in source
    assert 'java.util.List.of("selected")' in source
    assert "this.produceRuntime" in source
    assert state["required_runtime_value_producers"] == {"b1": ["label_catalog", "threshold_table"]}
    compile_run(tmp_path, source, """
        var world = new ServerLevel();
        tick(world, 6L); check(AuthoredStateModel.writes == 0);
        tick(world, 7L); check(AuthoredStateModel.writes == 1);
        check("selected".equals(AuthoredStateModel.label));
        tick(world, 7L); check(AuthoredStateModel.writes == 1);
        tick(world, 8L); check(AuthoredStateModel.writes == 1);
    """, extra_sources={"example/AuthoredStateModel.java": """
        package example;
        public class AuthoredStateModel {
            public static int writes;
            public static String label;
            public static void writeState_label(String value) { label = value; writes++; }
        }
    """})
