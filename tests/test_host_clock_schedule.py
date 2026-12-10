"""Source-owned cyclic time contract: no keyword routing or guessed API data."""
import json

import pytest
from jsonschema import Draft202012Validator

from minecraft_mod_ai.host_clock_schedule import (
    CLOCK_SCHEDULE_CONTRACT,
    CLOCK_SCHEDULE_SCHEMA,
    clock_schedule_sources,
    clock_time_sources,
    lower_clock_boundary_predicate,
    materialize_clock_schedule,
)
from minecraft_mod_ai.source_runtime_values import (
    collection_predicate_options,
    plan_runtime_value,
)


def observations(clock_name="qValue", schedule_name="dataValue"):
    return [
        {"name": clock_name, "type": "long", "observation": "arbitrary_label",
         "producer_value_ref": "real_inspected_read"},
        {"name": schedule_name, "type": "java.util.Map",
         "observation": "any_other_label", "source_contract": CLOCK_SCHEDULE_CONTRACT,
         "key_types": {"cycle_ticks": "long",
                       "start_offsets": "java.util.List"}},
    ]


def test_contract_not_words_controls_periodic_lowering():
    inputs = observations()
    expr = lower_clock_boundary_predicate(
        inputs, schedule_id="dataValue", time_id="qValue")
    assert "floorMod(qValue," in expr
    assert 'dataValue.get("start_offsets")' in expr
    assert "isEmpty" not in expr
    assert clock_schedule_sources(inputs) == inputs[1:]
    assert clock_time_sources(inputs) == inputs[:1]


@pytest.mark.parametrize("schedule", [
    {"cycle_ticks": 0, "start_offsets": [0]},
    {"cycle_ticks": 24, "start_offsets": []},
    {"cycle_ticks": 24, "start_offsets": [1, 8]},
    {"cycle_ticks": 24, "start_offsets": [0, 0]},
    {"cycle_ticks": 24, "start_offsets": [0, 24]},
    {"cycle_ticks": 24, "start_offsets": ["spring", "winter"]},
    {"cycle_ticks": 24, "start_offsets": ["2025-03-20"]},
    {"cycle_ticks": 24, "start_offsets": [0, 12, 6]},
    {"cycle_ticks": 24, "start_offsets": [0], "unknown": 2},
    {"cycle_ticks": True, "start_offsets": [0]},
])
def test_invalid_cyclic_schedules_rejected_before_java(schedule):
    with pytest.raises(ValueError, match="SOURCE_RUNTIME_CLOCK_SCHEDULE_"):
        materialize_clock_schedule(schedule)


def test_closed_typed_schedule_schema_and_unverified_provenance():
    from minecraft_mod_ai.llama_schema_transport import project_llama_transport_schema
    from minecraft_mod_ai.model_output_atomicity_contract import (
        _assert_closed_object_schemas,
    )
    _assert_closed_object_schemas(CLOCK_SCHEDULE_SCHEMA)
    schema = project_llama_transport_schema(CLOCK_SCHEDULE_SCHEMA)
    assert schema["additionalProperties"] is False
    plan = materialize_clock_schedule(
        {"cycle_ticks": 96000, "start_offsets": [0, 24000, 48000, 72000]})
    assert plan["source_contract"] == CLOCK_SCHEDULE_CONTRACT
    assert plan["provenance"] == "model_authored_configuration_unverified"
    assert "96000L" in plan["expression"]


def test_clock_pair_rejects_missing_invalid_and_ambiguous_bindings():
    inputs = observations()
    with pytest.raises(ValueError, match="SOURCE_MISSING_OR_AMBIGUOUS"):
        lower_clock_boundary_predicate(inputs, schedule_id="dataValue", time_id="missing")
    with pytest.raises(ValueError, match="SOURCE_MISSING_OR_AMBIGUOUS"):
        lower_clock_boundary_predicate(inputs, schedule_id="missing", time_id="qValue")
    with pytest.raises(ValueError, match="SOURCE_MISSING_OR_AMBIGUOUS"):
        lower_clock_boundary_predicate([*inputs, inputs[0]], schedule_id="dataValue",
                                       time_id="qValue")
    with pytest.raises(ValueError, match="SOURCE_MISSING_OR_AMBIGUOUS"):
        lower_clock_boundary_predicate(inputs[1:], schedule_id="dataValue",
                                       time_id="qValue")
    invalid = [{**inputs[0]}, inputs[1]]
    invalid[0].pop("producer_value_ref")
    with pytest.raises(ValueError, match="SOURCE_MISSING_OR_AMBIGUOUS"):
        lower_clock_boundary_predicate(invalid, schedule_id="dataValue",
                                       time_id="qValue")


def test_clock_schedule_abi_is_not_any_arbitrary_map():
    values = observations()
    values[1] = {**values[1], "key_types": {"other": "long"}}
    with pytest.raises(ValueError, match="ABI_UNVERIFIED"):
        lower_clock_boundary_predicate(values, schedule_id="dataValue", time_id="qValue")
    ordinary = [{"name": "dataValue", "type": "java.util.Map",
                 "key_types": {"cycle_ticks": "long"}}]
    assert clock_schedule_sources(ordinary) == []
    assert len(collection_predicate_options(ordinary, {})) == 1
    assert collection_predicate_options(observations()[1:], {}) == []


def _behavior(trigger, source):
    return {
        "behavior_id": "b1", "trigger": trigger, "source_quote": trigger,
        "intent": "Implement feature", "effects": "Implement feature",
        "runtime_state_reads": [source], "runtime_state_writes": [],
    }


class FormatRouter:
    def __init__(self, fmt="json_data"):
        self.calls = []
        self.fmt = fmt

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append((data_name, parameters))
        if data_name.startswith("runtime_value_kind_"):
            return {"source_kind": "authored_configuration"}
        if data_name.startswith("runtime_value_format_"):
            return {"format": self.fmt}
        if data_name.startswith("runtime_value_clock_schedule_"):
            return {"cycle_ticks": 64, "start_offsets": [0, 16, 32, 48]}
        if data_name.startswith("runtime_value_config_paged_"):
            # A root page selects a whole container shape. Its continuation
            # is a host-bound map, with the accepted key already recorded.
            variants = parameters.get("anyOf", [parameters])
            assert all(set(variant["properties"]) == {"root_kind", "root_text", "nodes", "has_more"}
                       and variant["additionalProperties"] is False for variant in variants)
            selected, = [variant for variant in variants
                         if variant["properties"]["root_kind"].get("const") == "map"]
            assert selected["properties"]["nodes"]["x-mmm-token-budgeted-array"] is True
            request = json.loads(messages[-1]["content"])
            assert request["container_keys"] == []
            first = request["accepted_sibling_count"] == 0
            assert request["accepted_map_keys"] == ([] if first else ["alpha"])
            response = {
                "root_kind": "map", "root_text": "",
                "nodes": [{"key": "alpha" if first else "beta", "kind": "integer", "text": "2"}],
                "has_more": first,
            }
            Draft202012Validator(parameters).validate(response)
            return response
        raise AssertionError(data_name)


def test_same_prompt_and_source_name_can_select_distinct_typed_formats():
    behavior = _behavior("Game time reaches the start", "start_times")
    first, second = FormatRouter(), FormatRouter("cyclic_tick_schedule")
    args = {"behavior": behavior, "source_name": "start_times",
            "callback_params": [{"type": "example.World", "name": "world"}]}
    ordinary = plan_runtime_value(first, **args)
    cyclic = plan_runtime_value(second, **args)
    assert "source_contract" not in ordinary
    assert [name.rsplit("_", 1)[-1] for name, _ in first.calls
            if name.startswith("runtime_value_config_paged_")] == ["0", "1"]
    assert cyclic["source_contract"] == CLOCK_SCHEDULE_CONTRACT
    assert any(name.startswith("runtime_value_format_") for name, _ in first.calls)
    assert any(name.startswith("runtime_value_format_") for name, _ in second.calls)


@pytest.mark.parametrize("text,name", [
    ("Start times are labels in a screen", "clock_start_times"),
    ("Game time reaches a new threshold", "time_clock_start"),
    ("A generic data table is consumed", "resource_map"),
    ("시간이 시작됨", "time_start"),
])
def test_prompt_keywords_cannot_force_a_cyclic_schedule(text, name):
    router = FormatRouter()
    value = plan_runtime_value(
        router, behavior=_behavior(text, name), source_name=name,
        callback_params=[{"type": "example.World", "name": "world"}])
    assert "source_contract" not in value
    assert value["java_type"] == "java.util.Map"


def test_clock_predicate_routes_by_explicit_contract_not_trigger_text(monkeypatch):
    from minecraft_mod_ai import host_callback_body, host_native_occurrence_predicate
    monkeypatch.setattr(host_native_occurrence_predicate,
                        "predicate_from_scoped_messages", lambda *args: None)
    monkeypatch.setattr(host_callback_body, "_validate_state", lambda *args: None)
    monkeypatch.setattr(host_callback_body, "validate_generated_java_source",
                        lambda source, *args: source)

    class BoundRouter:
        def __init__(self):
            self.calls = []
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append(data_name)
            assert "_bound_clock_pair" in data_name
            return {"schedule_id": "dataValue", "time_id": "qValue"}

    router = BoundRouter()
    frame = {
        "prefix": "private boolean check(long qValue, java.util.Map dataValue) {\n",
        "suffix": "\n}",
        "host_behavior_contract": _behavior("something unrelated", "any_other_label"),
        "host_runtime_value_inputs": observations(),
    }
    source = host_callback_body._author_predicate(
        router, [], "test", frame, {}, [], None)
    assert "floorMod(qValue," in source
    assert "isEmpty()" not in source
    assert frame["host_clock_time_binding"] == "qValue"
    assert len(router.calls) == 1


def test_unbound_clock_selection_fails_without_guessing_numeric_input(monkeypatch):
    from minecraft_mod_ai import host_callback_body, host_native_occurrence_predicate
    monkeypatch.setattr(host_native_occurrence_predicate,
                        "predicate_from_scoped_messages", lambda *args: None)
    class Router:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            return {"schedule_id": "dataValue", "time_id": "SOURCE_REQUIRED"}
    with pytest.raises(ValueError, match="CALLBACK_OPERATION_INVALID"):
        host_callback_body._author_predicate(
            Router(), [], "test",
            {"prefix": "private boolean check(long qValue, java.util.Map dataValue) {\n",
             "suffix": "\n}",
             "host_behavior_contract": _behavior("irrelevant", "any"),
             "host_runtime_value_inputs": observations()},
            {}, [], None)


def test_generic_map_lowerer_rejects_typed_schedule_directly():
    from minecraft_mod_ai.source_runtime_values import lower_collection_predicate
    with pytest.raises(ValueError, match="SOURCE_RUNTIME_COLLECTION_TYPED_CONTRACT_MISMATCH"):
        lower_collection_predicate(
            {"map_id": "dataValue", "key": "cycle_ticks", "present": True},
            observations(), {})


def test_event_only_true_cannot_short_circuit_materialized_schedule(monkeypatch):
    from minecraft_mod_ai import host_callback_body, host_native_occurrence_predicate
    monkeypatch.setattr(host_native_occurrence_predicate,
                        "predicate_from_scoped_messages", lambda *args: "true")
    monkeypatch.setattr(host_callback_body, "_validate_state", lambda *args: None)
    monkeypatch.setattr(host_callback_body, "validate_generated_java_source",
                        lambda source, *args: source)

    class PairRouter:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert "_bound_clock_pair" in data_name
            return {"schedule_id": "dataValue", "time_id": "qValue"}

    frame = {
        "prefix": "private boolean test(long qValue, java.util.Map dataValue) {\n",
        "suffix": "\n}",
        "host_behavior_contract": _behavior("run a task", "dataValue"),
        "host_runtime_value_inputs": observations(),
    }
    source = host_callback_body._author_predicate(
        PairRouter(), [], "event_guard", frame, {}, [], None)
    assert "floorMod(" in source
    assert "return true;" not in source


def test_ordinary_event_predicate_remains_independent_of_typed_schedules(monkeypatch):
    from minecraft_mod_ai import host_callback_body, host_native_occurrence_predicate
    monkeypatch.setattr(host_native_occurrence_predicate,
                        "predicate_from_scoped_messages", lambda *args: "true")
    monkeypatch.setattr(host_callback_body, "_validate_state", lambda *args: None)
    monkeypatch.setattr(host_callback_body, "validate_generated_java_source",
                        lambda source, *args: source)

    class NoRouter:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("an event-only predicate requires no cyclic choices")
    frame = {
        "prefix": "private boolean test() {\n", "suffix": "\n}",
        "host_behavior_contract": _behavior("normal event", "payload"),
        "host_runtime_value_inputs": [],
    }
    assert "return true;" in host_callback_body._author_predicate(
        NoRouter(), [], "native_guard", frame, {}, [], None)
