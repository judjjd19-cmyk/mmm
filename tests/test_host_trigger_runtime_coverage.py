"""A callback must consume the observations that define its occurrence.

These are dataflow checks, not a special-case season/calendar prompt.
"""
from __future__ import annotations

import pytest

from minecraft_mod_ai.host_rule_provenance import RuleMissingRuntimeProducer
from minecraft_mod_ai.host_source_callback_values import (
    verify_callback_trigger_value_uses, verify_callback_value_uses,
)

BEHAVIOR = {
    "behavior_id": "generic_behavior",
    "trigger": "Game time reaches the start of a configured boundary",
    "runtime_state_reads": ["game_time", "boundary_table", "selected_item"],
}

INPUTS = [
    {"name": "__mmmRuntime0", "type": "long", "observation": "game_time"},
    {"name": "__mmmRuntimeValue1", "type": "java.util.Map",
     "observation": "boundary_table"},
    {"name": "__mmmRuntime2", "type": "String", "observation": "selected_item"},
]

def _method(expression):
    return (
        "private boolean matchesBehaviorGeneric(long __mmmRuntime0, "
        "java.util.Map __mmmRuntimeValue1, String __mmmRuntime2) {"
        "return " + expression + ";}"
    )


def test_config_presence_cannot_replace_required_live_trigger_observation():
    with pytest.raises(RuleMissingRuntimeProducer, match="runtime_read_not_consumed"):
        verify_callback_trigger_value_uses(
            BEHAVIOR, INPUTS, _method('__mmmRuntimeValue1.containsKey("boundary")'))


def test_required_observation_reaches_the_returned_predicate():
    verify_callback_trigger_value_uses(
        BEHAVIOR, INPUTS, _method("__mmmRuntime0 >= 0L"))


def test_non_trigger_inputs_remain_required_by_full_consumer_gate():
    # selected_item need not be tested in the trigger. It still must be used
    # by the combined condition/effect before a feature is admitted.
    verify_callback_trigger_value_uses(
        BEHAVIOR, INPUTS, _method("__mmmRuntime0 >= 0L"))
    with pytest.raises(RuleMissingRuntimeProducer):
        verify_callback_value_uses(
            BEHAVIOR, INPUTS, [_method("__mmmRuntime0 >= 0L")])


def test_guarded_effect_does_not_certify_unused_trigger_source():
    source = _method('__mmmRuntimeValue1.containsKey("boundary")')
    source = source.replace("return ", "if (__mmmRuntime2 != null) return ")
    with pytest.raises(RuleMissingRuntimeProducer):
        verify_callback_trigger_value_uses(BEHAVIOR, INPUTS, source)


def test_missing_consumer_has_distinct_repair_action_from_missing_producer():
    unconsumed = RuleMissingRuntimeProducer(
        "b1", [{"name": "clock", "reason": "runtime_read_not_consumed"}])
    assert "repair the condition/effect consumer" in str(unconsumed)
    assert "materialize a producing content/source module" not in str(unconsumed)
    absent = RuleMissingRuntimeProducer(
        "b1", [{"name": "clock", "reason": "no_inspected_semantic_source"}])
    assert "materialize a producing content/source module" in str(absent)


def test_actual_predicate_author_retries_unrelated_map_then_accepts_live_source(monkeypatch):
    """The model's observed bad choice is rejected at source authoring time."""
    from minecraft_mod_ai.host_callback_body import _author_predicate
    from minecraft_mod_ai import host_typed_state_values

    monkeypatch.setattr(
        host_typed_state_values, "callback_value_sources",
        lambda _scoped, _frame, kind, **kwargs: (
            {"clock": "__mmmRuntime0"} if kind == "long"
            else {"unrelated_height": "serverLevel.getHeight()",
                  "unrelated_hash": "__mmmRuntimeValue1.hashCode()"}
            if kind == "int" else {}),
    )
    frame = {
        "kind": "method",
        "prefix": "private boolean matchesBehaviorGeneric(long __mmmRuntime0, java.util.Map __mmmRuntimeValue1) {\n",
        "suffix": "\n}",
        "host_observed_source_name": "checked runtime observation",
        "host_behavior_contract": BEHAVIOR,
        "host_runtime_value_inputs": INPUTS,
    }

    class Router:
        def __init__(self):
            self.calls = []
            self.schemas = []

        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append(data_name)
            self.schemas.append(parameters)
            if len(self.calls) == 1:
                return {"map_id": "__mmmRuntimeValue1",
                        "key": "boundary", "present": True}
            return {"source_id": "long_clock", "operator": ">=", "value": 0}

    router = Router()
    result = _author_predicate(router, [], "generic_checked_predicate",
                               frame, {}, [], None)
    assert "__mmmRuntime0 >= 0" in result
    assert "containsKey" not in result
    assert len(router.calls) == 2
    # The incompatible map-only predicate is excluded from the JSON schema
    # before even the first model response; it cannot be accepted by guessing.
    import json
    assert "map_id" not in json.dumps(router.schemas[0])
    assert "long_clock" in json.dumps(router.schemas[0])
    assert "int_unrelated_height" not in json.dumps(router.schemas[0])
    assert "int_unrelated_hash" not in json.dumps(router.schemas[0])