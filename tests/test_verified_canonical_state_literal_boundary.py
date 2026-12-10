"""Production regression for the 2026-10-25 callback state-value failure.

A verified, source-owned event must not use arbitrary Java calls as a
substitute for its mandatory typed canonical state writes.
"""
import json

import pytest

from minecraft_mod_ai.host_callback_body import author_callback_body
from minecraft_mod_ai.host_typed_state_values import (
    lower_typed_java_value,
    typed_value_schema,
)


class Router:
    def __init__(self, values):
        self.values = iter(values)
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append((data_name, parameters))
        return next(self.values)


def _frame():
    return {
        "kind": "method",
        "prefix": "private boolean apply(example.Target target) {\n",
        "suffix": "\n}",
        "host_behavior_contract": {
            "behavior_id": "unlock_world", "intent": "Unlock colonization",
            "state_writes": ["unlock", "world_label"],
        },
        "host_state_access": [{
            "owner": "example.AuthoredStateModel",
            "methods": [
                {"name": "writeState_unlock",
                 "signature": "public static void writeState_unlock(boolean value);"},
                {"name": "writeState_world_label",
                 "signature": "public static void writeState_world_label(String value);"},
            ],
        }],
    }


def _verified_source():
    return [{"role": "user", "content": json.dumps({
        "verified_event_callback": {
            "event_id": "example.Command.EVENT",
            "parameters": ["example.Target"],
        },
        "callback_input_api": [],
    })}]


def test_verified_callback_never_asks_for_freeform_effect_calls():
    router = Router([{"value": True}, {"value": "colonized"}])
    source = author_callback_body(
        router, _verified_source(), data_name="colonization",
        frame=_frame(), effect_receipt=True,
    )
    assert "example.AuthoredStateModel.writeState_unlock(true);" in source
    assert 'example.AuthoredStateModel.writeState_world_label("colonized");' in source
    assert source.count("__mmmHostEffectApplied = true;") == 2
    assert "return __mmmHostEffectApplied;" in source
    assert len(router.calls) == 2
    assert all("_operation_" not in name for name, _ in router.calls)
    assert router.calls[0][1]["properties"]["value"]["type"] == "boolean"
    assert router.calls[1][1]["properties"]["value"]["type"] == "string"


def test_bad_expression_cannot_become_boolean_state_value():
    router = Router([
        {"value": "source.getPlayer().removeAllEffects();"},
        {"value": "source.getPlayer().removeAllEffects();"},
    ])
    with pytest.raises(ValueError, match="CALLBACK_OPERATION_INVALID"):
        author_callback_body(
            router, _verified_source(), data_name="rejected",
            frame=_frame(), effect_receipt=True,
        )
    assert len(router.calls) == 2
    assert all("_operation_" not in name for name, _ in router.calls)


def test_verified_callback_can_supply_a_live_input_to_a_state_writer():
    frame = _frame()
    frame["prefix"] = "private boolean apply(example.Target target, String selected) {\n"
    messages = _verified_source()
    task = json.loads(messages[0]["content"])
    task["verified_event_callback"]["parameters"].append("String")
    messages[0]["content"] = json.dumps(task)
    router = Router([{"value": True}, {"source_id": "v0"}])
    source = author_callback_body(
        router, messages, data_name="dynamic_value", frame=frame, effect_receipt=True,
    )
    assert "example.AuthoredStateModel.writeState_world_label(selected);" in source
    branches = router.calls[1][1]["oneOf"]
    sources = [branch["properties"]["source_id"] for branch in branches
               if "source_id" in branch["properties"]]
    assert len(sources) == 1
    assert sources[0]["enum"] == ["v0"]


def test_canonical_writes_can_consume_typed_values_from_source_owned_maps():
    frame = _frame()
    frame["prefix"] = "private boolean apply(example.Target target, java.util.Map policy) {\n"
    frame["host_runtime_value_inputs"] = [{
        "name": "policy", "type": "java.util.Map", "observation": "policy_table",
        "key_types": {"enabled": "boolean", "label": "java.lang.String", "weight": "long"},
    }]
    messages = _verified_source()
    task = json.loads(messages[0]["content"])
    task["verified_event_callback"]["parameters"].append("java.util.Map")
    messages[0]["content"] = json.dumps(task)
    router = Router([{"source_id": "v0"}, {"source_id": "v0"}])
    source = author_callback_body(router, messages, data_name="configuration_values",
                                  frame=frame, effect_receipt=True)
    assert 'writeState_unlock((java.lang.Boolean) policy.get("enabled"));' in source
    assert 'writeState_world_label((java.lang.String) policy.get("label"));' in source
    assert 'policy.get("weight")' not in source


@pytest.mark.parametrize("row,java_type,expected", [
    ({"value": True}, "boolean", "true"),
    ({"value": False}, "boolean", "false"),
    ({"value": 27}, "int", "27"),
    ({"value": 27}, "long", "27L"),
    ({"value": 1.25}, "double", "1.25d"),
    ({"value": "hello\\\"; target.kill(); //"}, "String",
     '"hello\\\\\\\"; target.kill(); //"'),
])
def test_host_renders_typed_java_literals(row, java_type, expected):
    assert lower_typed_java_value(row, java_type) == expected


@pytest.mark.parametrize("row,java_type", [
    ({"value": "false;"}, "boolean"),
    ({"value": True}, "long"),
    ({"value": 2 ** 63}, "long"),
    ({"value": float("inf")}, "double"),
    ({"expression": "target.mutate();"}, "boolean"),
])
def test_host_rejects_invalid_typed_values(row, java_type):
    with pytest.raises(ValueError):
        lower_typed_java_value(row, java_type)


def test_typed_schema_uses_scalar_not_source_expression():
    schema = typed_value_schema("boolean")
    assert schema["properties"] == {"value": {"type": "boolean"}}
    assert "expression" not in schema["properties"]
