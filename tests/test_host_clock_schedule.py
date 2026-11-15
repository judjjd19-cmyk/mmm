"""Native clock recurrence without using model-selected unrelated booleans.

These fixtures use neutral vocabulary (phase/time), not the captured request's
season/calendar names. Regression 37 had a string-valued boundary list that
passed the Java List ABI while its predicate picked isEmpty() twice.
"""
import pytest

from minecraft_mod_ai.host_clock_schedule import (
    CLOCK_SCHEDULE_CONTRACT, CLOCK_SCHEDULE_SCHEMA,
    is_clock_boundary_source, lower_clock_boundary_predicate,
    materialize_clock_schedule,
)


def _behavior():
    return {
        "behavior_id": "generic_timing",
        "trigger": "Game time reaches the start of a phase",
        "runtime_state_reads": ["game_time", "phase_start_times"],
    }


def _inputs():
    return [
        {"name": "gameTick", "type": "long", "observation": "game_time"},
        {"name": "boundaryMap", "type": "java.util.Map",
         "observation": "phase_start_times",
         "source_contract": CLOCK_SCHEDULE_CONTRACT,
         "key_types": {"cycle_ticks": "long",
                       "start_offsets": "java.util.List"}},
    ]


def test_world_clock_schedule_requires_declared_boundary_source_not_any_time_value():
    assert is_clock_boundary_source(_behavior(), "phase_start_times")
    assert not is_clock_boundary_source(_behavior(), "game_time")
    assert not is_clock_boundary_source(
        {**_behavior(), "trigger": "When the player jumps"}, "phase_start_times")
    assert not is_clock_boundary_source(
        {**_behavior(), "runtime_state_reads": ["game_time"]}, "phase_start_times")
    assert not is_clock_boundary_source(
        {**_behavior(), "runtime_state_reads": ["current_schedule_time"]},
        "current_schedule_time")
    assert not is_clock_boundary_source(
        {**_behavior(), "trigger": "Game time changes"},
        "phase_start_times")


@pytest.mark.parametrize("schedule,error", [
    ({"cycle_ticks": 0, "start_offsets": [0]}, "CYCLE"),
    ({"cycle_ticks": 24, "start_offsets": []}, "STARTS"),
    ({"cycle_ticks": 24, "start_offsets": [1, 8]}, "ORDER"),
    ({"cycle_ticks": 24, "start_offsets": [0, 0]}, "ORDER"),
    ({"cycle_ticks": 24, "start_offsets": [0, 24]}, "STARTS"),
    ({"cycle_ticks": 24, "start_offsets": ["spring", "winter"]}, "STARTS"),
    ({"cycle_ticks": 24, "start_offsets": ["2025-03-20"]}, "STARTS"),
    ({"cycle_ticks": 24, "start_offsets": [0, 12, 6]}, "ORDER"),
    ({"cycle_ticks": 24, "start_offsets": [0], "unknown": 2}, "SHAPE"),
    ({"cycle_ticks": True, "start_offsets": [0]}, "CYCLE"),
])
def test_clock_schedule_rejects_untyped_and_noncyclic_configurations(schedule, error):
    with pytest.raises(ValueError, match="SOURCE_RUNTIME_CLOCK_SCHEDULE_" + error):
        materialize_clock_schedule(schedule)


def test_clock_schedule_validated_java_abi_and_closed_llama_schema():
    from minecraft_mod_ai.model_output_atomicity_contract import _assert_closed_object_schemas
    from minecraft_mod_ai.llama_schema_transport import project_llama_transport_schema
    _assert_closed_object_schemas(CLOCK_SCHEDULE_SCHEMA)
    schema = project_llama_transport_schema(CLOCK_SCHEDULE_SCHEMA)
    assert set(schema["properties"]) == {"cycle_ticks", "start_offsets"}
    assert schema["additionalProperties"] is False
    plan = materialize_clock_schedule(
        {"cycle_ticks": 96000, "start_offsets": [0, 24000, 48000, 72000]})
    assert plan["source_contract"] == CLOCK_SCHEDULE_CONTRACT
    assert plan["java_type"] == "java.util.Map"
    assert plan["provenance"] == "model_authored_configuration_unverified"
    assert "96000L" in plan["expression"]
    assert "java.util.List.of(0L, 24000L, 48000L, 72000L)" in plan["expression"]


def test_host_predicate_requires_actual_time_and_typed_schedule():
    expression = lower_clock_boundary_predicate(_behavior(), _inputs())
    assert "java.lang.Math.floorMod(gameTick," in expression
    assert "boundaryMap.get(\"cycle_ticks\")" in expression
    assert "boundaryMap.get(\"start_offsets\")" in expression
    assert ".isEmpty()" not in expression
    assert "java.lang.Long.valueOf(" in expression


def test_host_predicate_rejects_missing_or_ambiguous_clock_owner():
    with pytest.raises(ValueError, match="CALLBACK_CLOCK_SCHEDULE_SOURCE_MISSING_OR_AMBIGUOUS"):
        lower_clock_boundary_predicate(_behavior(), _inputs()[1:])
    with pytest.raises(ValueError, match="CALLBACK_CLOCK_SCHEDULE_SOURCE_MISSING_OR_AMBIGUOUS"):
        lower_clock_boundary_predicate(_behavior(), [*_inputs(), _inputs()[0]])
    assert lower_clock_boundary_predicate(
        {**_behavior(), "trigger": "When the player jumps"}, _inputs()) is None
    assert lower_clock_boundary_predicate(_behavior(), _inputs()[:1]) is None


def test_clock_schedule_generation_uses_typed_contract_not_generic_json():
    from minecraft_mod_ai.source_runtime_values import plan_runtime_value
    class Router:
        def __init__(self):
            self.calls = []
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append((data_name, parameters))
            if data_name.startswith("runtime_value_kind_"):
                return {"source_kind": "authored_configuration"}
            if data_name.startswith("runtime_value_clock_schedule_"):
                assert parameters == CLOCK_SCHEDULE_SCHEMA
                return {"cycle_ticks": 64, "start_offsets": [0, 8, 16, 24]}
            raise AssertionError("unexpected generic config request: " + data_name)
    router = Router()
    result = plan_runtime_value(
        router, behavior=_behavior(), source_name="phase_start_times",
        callback_params=[{"type": "example.World", "name": "world"}])
    assert result["java_type"] == "java.util.Map"
    assert result["source_contract"] == CLOCK_SCHEDULE_CONTRACT
    assert result["runtime_verified"] is False
    # The host, not a model-selected source-kind guess, owns the
    # distinction between live world time and immutable boundary data.
    assert [name.startswith("runtime_value_clock_schedule_")
            for name, _ in router.calls] == [True]


def test_host_authored_clock_predicate_does_not_call_unrelated_boolean_choices(monkeypatch):
    from minecraft_mod_ai import host_callback_body
    monkeypatch.setattr(host_callback_body, "_validate_state", lambda *a: None)
    monkeypatch.setattr(host_callback_body, "validate_generated_java_source",
                        lambda source, *a, **kw: source)
    frame = {
        "prefix": "private boolean matches(long gameTick, java.util.Map boundaryMap) {\n",
        "suffix": "\n}",
        "host_behavior_contract": _behavior(),
        "host_runtime_value_inputs": _inputs(),
    }
    class NoModel:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("world clock predicate must be deterministic")
    source = host_callback_body._author_predicate(
        NoModel(), [], "test_clock", frame, {}, [
            {"id": "v0", "expression": "boundaryMap.isEmpty()"}], None)
    assert "floorMod" in source
    assert "isEmpty" not in source


def test_host_rejects_unowned_clock_schedule_before_any_model_boolean_choice(monkeypatch):
    from minecraft_mod_ai import host_callback_body
    frame = {
        "prefix": "private boolean matches(long gameTick) {\n",
        "suffix": "\n}",
        "host_behavior_contract": _behavior(),
        "host_runtime_value_inputs": [_inputs()[0]],
    }
    class NoModel:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("unbound clock boundary cannot be model-guessed")
    with pytest.raises(ValueError, match="CALLBACK_CLOCK_SCHEDULE_SOURCE_REQUIRED"):
        host_callback_body._author_predicate(
            NoModel(), [], "clock_guard", frame, {}, [], None)


def test_clock_schedule_selection_never_accepts_live_value_choice():
    from minecraft_mod_ai.source_runtime_values import plan_runtime_value
    class OnlySchedule:
        def __init__(self):
            self.calls = []
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            self.calls.append((data_name, parameters))
            assert data_name.startswith("runtime_value_clock_schedule_")
            return {"cycle_ticks": 80, "start_offsets": [0, 20, 40, 60]}
    router = OnlySchedule()
    plan = plan_runtime_value(
        router, behavior=_behavior(), source_name="phase_start_times",
        callback_params=[{"type": "example.World", "name": "world"}])
    assert plan["source_contract"] == CLOCK_SCHEDULE_CONTRACT
    assert plan["runtime_verified"] is False
    assert len(router.calls) == 1
