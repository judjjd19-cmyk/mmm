"""An API read can only provide values in the same original-source clause."""
import pytest

from minecraft_mod_ai.runtime_source_scheduler import (
    _source_member_has_semantic_evidence,
)


@pytest.mark.parametrize("quote", [
    "Calculate hunger from food. Calculate weather from game time.",
    "Calculate hunger from food; calculate weather from game time.",
    "Calculate hunger from food, calculate weather from game time.",
    "Calculate hunger from food and weather from game time.",
    "Calculate hunger from food\nCalculate weather from game time.",
])
def test_get_game_time_cannot_claim_hunger_in_another_relation(quote):
    assert not _source_member_has_semantic_evidence(
        "hunger", "getGameTime", quote)


@pytest.mark.parametrize("quote", [
    "Derive phase map from actual game time.",
    "Compute phase map using actual game clock.",
    "Phase map based on actual game ticks.",
    "Calculate hunger from food; derive phase map from actual game time.",
])
def test_real_same_clause_clock_dependency_remains_available(quote):
    assert _source_member_has_semantic_evidence(
        "phase_map", "getGameTime", quote)


def test_direct_inspected_getter_remains_valid_without_original_clause():
    assert _source_member_has_semantic_evidence(
        "player_hunger", "getPlayerHunger", "")


def test_unrelated_dynamic_getters_never_pass_without_original_clause():
    assert not _source_member_has_semantic_evidence(
        "hunger", "getGameTime", "")



def test_model_cannot_use_reward_amount_as_game_clock_divisor():
    """Type-correct code and a real live getter do NOT authorize cross-clause numbers."""
    from minecraft_mod_ai.runtime_source_graph import RuntimeSourceWorkRequired
    from minecraft_mod_ai.source_runtime_values import plan_runtime_value

    class Author:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert set(parameters["properties"]) == {"implementation"}
            return {"implementation": 'return java.util.Map.of("phase", world.getGameTime() / 9000L);'}

    behavior = {
        "behavior_id": "clock-derived",
        "requirement_id": "original-req",
        "source_quote": (
            "Give 9000 experience points as a reward. "
            "Derive phase map from actual game time."),
        "trigger": "World tick", "effects": "Show the current phase",
        "runtime_state_reads": ["phase_map"], "runtime_state_writes": [],
    }
    symbols = {
        "example.World": {"kind": "CLASS", "owner": "example.World"},
        "clock": {"kind": "METHOD", "owner": "example.World",
                  "name": "getGameTime", "access": 1,
                  "parameters": [], "return_type": "long"},
    }
    with pytest.raises(RuntimeSourceWorkRequired) as error:
        plan_runtime_value(
            Author(), behavior=behavior, source_name="phase_map",
            callback_params=[{"name": "world", "type": "example.World"}],
            symbols=symbols, strict_source=True,
            required_java_type="java.util.Map", allow_source_authoring=True,
        )
    assert "SOURCE_AUTHOR_UNGROUNDED_NUMERIC_LITERAL" in error.value.graph[
        "blocking_reason"]


def test_source_owned_clock_divisor_remains_producible():
    from minecraft_mod_ai.source_runtime_values import plan_runtime_value

    class Author:
        def generate_structured_data(self, role, messages, *, data_name, parameters):
            assert set(parameters["properties"]) == {"implementation"}
            return {"implementation": 'return java.util.Map.of("phase", world.getGameTime() / 9000L);'}

    behavior = {
        "behavior_id": "clock-derived",
        "requirement_id": "original-req",
        "source_quote": "Derive phase map from actual game time in 9000 tick intervals.",
        "trigger": "World tick", "effects": "Show the current phase",
        "runtime_state_reads": ["phase_map"], "runtime_state_writes": [],
    }
    symbols = {
        "example.World": {"kind": "CLASS", "owner": "example.World"},
        "clock": {"kind": "METHOD", "owner": "example.World",
                  "name": "getGameTime", "access": 1,
                  "parameters": [], "return_type": "long"},
    }
    plan = plan_runtime_value(
        Author(), behavior=behavior, source_name="phase_map",
        callback_params=[{"name": "world", "type": "example.World"}],
        symbols=symbols, strict_source=True,
        required_java_type="java.util.Map", allow_source_authoring=True,
    )
    assert "9000L" in plan["expression"]
    assert plan["runtime_verified"] is False
