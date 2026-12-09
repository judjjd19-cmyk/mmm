"""A feature without an inspected occurrence cannot be 'implemented' by no-arg code."""
from __future__ import annotations

import pytest
import json

from minecraft_mod_ai.first_pass_java_source import compose_first_pass_java
from minecraft_mod_ai.source_owned_hook import SourceHookUnavailable


def test_member_author_registers_the_existing_action_with_its_exact_input_and_result():
    from minecraft_mod_ai.construction_file_author import _check_entrypoint
    from minecraft_mod_ai.source_ui_actions import source_ui_callback

    record = {"source_requirement_id": "reward", "trigger": "Player confirms the selected amount",
              "server_action": {"intent": "Store the amount", "inputs": [
                  {"name": "amount", "label": "Amount", "type": "int", "minimum": 1, "maximum": 10},
              ]}}
    callback = {**source_ui_callback(record, package="example"), "source_ui_record": record}
    behavior = {"behavior_id": "manual", "requirement_id": "reward", "trigger": record["trigger"],
                "intent": "Store the amount", "state_writes": ["amount"]}
    spec = {"target_path": "src/main/java/example/Feature.java", "language": "java", "side": "COMMON",
            "bindings": {"package_name": "example", "class_name": "Feature",
                         "request_feature_entrypoint": "example.Feature", "parent_requirement_id": "reward",
                         "construction_behaviors_json": json.dumps([behavior]),
                         "source_ui_callbacks_json": json.dumps([callback])}}

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            task = json.loads(messages[-1]["content"])
            if "_typed_condition_scoped_value_body" in data_name:
                assert "implementation" in parameters["properties"]
                return {"implementation": "return input_0 > 0;"}
            assert "_required_state_amount" in data_name
            assert task["verified_value_sources"] == {"v0": "input_0"}
            return {"source_id": "v0"}

    source = compose_first_pass_java(
        Router(), spec, [], behaviors=[behavior],
        construction_context={"symbols": {}, "host_source_owned": True, "host_state_access": [{
            "owner": "example.AuthoredStateModel", "methods": [
                {"name": "writeState_amount", "signature": "public static void writeState_amount(int value);"},
            ],
        }]},
    )
    assert callback["event_field"] + ".register(this::" in source
    assert "example.AuthoredStateModel.writeState_amount(input_0);" in source
    assert "return 0;" in source and "return 1;" in source
    _check_entrypoint(source, spec)
    with pytest.raises(ValueError, match="UI_LISTENER_REGISTRATION"):
        _check_entrypoint(source.replace(callback["event_field"] + ".register", "OTHER.register"), spec)


def test_source_owned_feature_requires_inspected_runtime_occurrence(monkeypatch):
    monkeypatch.setattr(
        "minecraft_mod_ai.host_fabric_callback_abi.callback_interfaces",
        lambda symbols, side: [],
    )

    class NoUnsafeCoder:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("do not generate an arbitrary callback/registrar")

        def generate_java_source(self, *args, **kwargs):
            raise AssertionError("no unchecked Java source must be authored")

    spec = {
        "target_path": "src/main/java/example/Callback.java", "language": "java",
        "requirement": "Perform world interaction",
        "bindings": {
            "package_name": "example", "class_name": "Callback",
            "request_feature_entrypoint": True,
        },
    }
    behaviors = [{
        "behavior_id": "generic", "intent": "Interact with world",
        "source_quote": "Interact with world", "effects": "Real world interaction",
    }]
    with pytest.raises((SourceHookUnavailable, ValueError), match=(
            "SOURCE_HOOK_PRODUCER_REQUIRED|JAVA_HOST_FABRIC_EVENT_ABI_UNAVAILABLE")):
        compose_first_pass_java(
            NoUnsafeCoder(), spec, [], behaviors=behaviors,
            construction_context={
                "symbols": {}, "authoring_contract": {},
                "host_source_owned": True,
            })


def test_source_ui_writes_into_the_callers_world_state():
    from minecraft_mod_ai.host_prerequisite_api import java_api_declarations
    from minecraft_mod_ai.host_typed_state_access import state_access_contract
    from minecraft_mod_ai.production_state_compiler import render_production_state_java
    from minecraft_mod_ai.source_ui_actions import source_ui_callback

    record = {
        "source_requirement_id": "survey", "trigger": "Player submits the measurement",
        "server_action": {"intent": "Record the measurement for this dimension", "inputs": [
            {"name": "measurement", "label": "Measurement", "type": "int", "minimum": 1, "maximum": 10},
        ]},
    }
    callback = {**source_ui_callback(record, package="example"), "source_ui_record": record}
    behavior = {"behavior_id": "measure", "requirement_id": "survey", "trigger": record["trigger"],
                "intent": record["server_action"]["intent"], "state_writes": ["measurement", "total"],
                "runtime_state_reads": ["measurement"], "state_reads": ["limit"]}
    state = {"specification": {"variables": [
        {"name": name, "owner": "world", "type": "int", "default": "0"}
        for name in ("measurement", "total", "limit")
    ]}}
    state_source = render_production_state_java(state, package_name="example")
    access = state_access_contract([java_api_declarations(state_source, path="AuthoredStateModel.java")])
    spec = {"target_path": "src/main/java/example/Feature.java", "language": "java", "side": "COMMON",
            "bindings": {"package_name": "example", "class_name": "Feature",
                         "request_feature_entrypoint": "example.Feature", "parent_requirement_id": "survey",
                         "construction_behaviors_json": json.dumps([behavior]),
                         "source_ui_callbacks_json": json.dumps([callback]),
                         "shared_state_contract_json": json.dumps(state)}}
    source_type = "net.minecraft.commands.CommandSourceStack"
    level_type = "net.minecraft.server.level.ServerLevel"
    key_type = "net.minecraft.resources.ResourceKey"
    id_type = "net.minecraft.resources.Identifier"
    symbols = {name: {"kind": "CLASS", "owner": name, "access": 1}
               for name in (source_type, level_type, key_type, id_type)}
    for owner, method, result in ((source_type, "getLevel", level_type),
                                  (level_type, "dimension", key_type), (key_type, "identifier", id_type)):
        symbols[owner + "#" + method] = {"kind": "METHOD", "owner": owner, "name": method,
                                          "access": 1, "parameters": [], "return_type": result}

    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            task = json.loads(messages[-1]["content"])
            if "_predicate" in data_name:
                keys = {value[1]: key for key, value in task["numeric_sources"].items()}
                return {"left_id": keys["__mmmRuntime0"], "operator": ">",
                        "right_id": keys["example.AuthoredStateModel.readState_limit(__mmmStateContext)"]}
            assert "_required_state_" in data_name
            key = next(key for key, value in task["verified_value_sources"].items()
                       if value == "__mmmRuntime0")
            return {"source_id": key}

    source = compose_first_pass_java(
        Router(), spec, [], behaviors=[behavior],
        construction_context={"symbols": symbols, "host_source_owned": True, "host_state_access": access},
    )
    assert "source.getLevel()" in source
    assert '"world", __mmmStateOwner.dimension().identifier().toString()' in source
    assert "final var __mmmRuntime0 = input_0;" in source
    assert "return __mmmRuntime0 > example.AuthoredStateModel.readState_limit(__mmmStateContext);" in source
    transaction = source.partition(".applyCallbackState(")[2]
    assert "writeState_measurement(__mmmRuntime0, __mmmStateContext);" in transaction
    assert "writeState_total(__mmmRuntime0, __mmmStateContext);" in transaction
