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
