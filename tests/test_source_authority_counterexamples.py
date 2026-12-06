"""Reproducible counterexamples for false semantic-source and work authority.

No logs, exception-code tailoring, or fake Minecraft runtime needed: these
exercise the actual production source planner, rule selector, and worksheet
acceptance boundaries.
"""
import pytest

from minecraft_mod_ai.runtime_source_authority import explicitly_owned_design_data
from minecraft_mod_ai.runtime_source_graph import RuntimeSourceWorkRequired
from minecraft_mod_ai.runtime_source_scheduler import _source_member_has_semantic_evidence
from minecraft_mod_ai.source_runtime_values import plan_runtime_value
from minecraft_mod_ai.source_cardinality_authority import (
    validate_source_record_total,
)
from minecraft_mod_ai.worksheet_semantic_completion import (
    _require_source_anchored_tail,
)


def _behavior():
    return {
        "behavior_id": "stamina-decreases",
        "requirement_id": "original-1",
        "source_quote": (
            "While the player runs, stamina decreases continuously. "
            "HUD shows the changing stamina."),
        "intent": "Show changing stamina",
        "trigger": "Player begins sprinting",
        "effects": "Stamina decreases over time",
        "runtime_state_reads": ["stamina"],
        "runtime_state_writes": [],  # malicious/incorrect plan omission
    }


class WrongStaticRouter:
    def __init__(self):
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        self.calls.append(data_name)
        if data_name.startswith("runtime_source_producer_contract_"):
            return {"producer_format": "immutable_integer"}
        if data_name.startswith("design_data_nodes_"):
            return {
                "root_kind": "integer", "root_text": "100",
                "nodes": [], "has_more": False,
            }
        raise AssertionError(data_name)


def test_dynamic_world_state_cannot_be_converted_into_readonly_integer():
    from minecraft_mod_ai.construction_behavior_state import (
        _runtime_owned_state_reference,
    )
    assert not _runtime_owned_state_reference("stamina")
    b = _behavior()
    router = WrongStaticRouter()
    with pytest.raises(RuntimeSourceWorkRequired):
        plan_runtime_value(
            router, behavior=b, source_name="stamina",
            callback_params=[{"name": "world", "type": "example.World"}],
            binding={"binding": "world_state", "original_name": "stamina",
                     "semantic_status": "host_classified_unbound_read"},
            symbols={"example.World": {
                "kind": "CLASS", "owner": "example.World", "access": 1}},
            source_records=[],
            strict_source=True, allow_source_authoring=True,
        )
    assert not any(name.startswith("design_data_nodes_")
                   for name in router.calls)


def test_explicit_named_readonly_owner_may_author_design_data():
    b = {**_behavior(),
         "source_quote": "Use the original stamina configuration for HUD colors.",
         "effects": "Update HUD appearance from a static policy"}
    rows = [{"record_ref": "resources_and_ui.data_resources[1]",
             "record": {"source_requirement_id": "original-1",
                        "source_value_name": "stamina",
                        "kind": "configuration"}}]
    assert explicitly_owned_design_data(
        b, "stamina",
        {"binding": "world_state", "original_name": "stamina",
         "semantic_status": "host_classified_unbound_read"}, rows)
    assert not explicitly_owned_design_data(
        b, "stamina", None, [{**rows[0], "record": {
            "source_requirement_id": "original-1", "kind": "configuration"}}])
    assert not explicitly_owned_design_data(
        {**b, "runtime_state_writes": ["stamina"]}, "stamina", None, rows)


@pytest.mark.parametrize("source", [
    "player_hunger", "stamina_level", "player_inventory", "weather_strength",
])
def test_time_getter_does_not_claim_unrelated_runtime_state(source):
    quote = ("When game time advances, player hunger decreases and the HUD "
             "shows the remaining hunger.")
    assert not _source_member_has_semantic_evidence(
        source, "getGameTime", quote)
    assert _source_member_has_semantic_evidence(
        "game_time", "getGameTime", quote)


def test_unpinned_unrelated_boolean_cannot_replace_stamina_predicate():
    from minecraft_mod_ai.host_rule_author import RuleAuthor
    from minecraft_mod_ai.host_rule_program import RuleProgram
    from minecraft_mod_ai.host_rule_provenance import RuleMissingRuntimeProducer
    world = "example.World"
    symbols = {
        world: {"kind": "CLASS", "owner": world, "access": 1},
        "is_raining": {"kind": "METHOD", "owner": world,
                       "name": "isRaining", "return_type": "boolean",
                       "parameters": [], "access": 1},
    }
    program = RuleProgram(
        symbols, [
            {"name": "world", "type": world},
            {"name": "stamina", "type": "long"},
        ], {"behavior_id": "stamina-decreases",
            "trigger": "When player starts sprinting",
            "state_reads": [], "state_writes": []},
        owner="example.Bridge",
        target_path="src/main/java/example/Bridge.java",
    )
    program.behavior["runtime_source_values"] = {
        "world_state": program.inputs[0],
        "stamina_level": program.inputs[1],
    }
    class Router:
        def generate_structured_data(self, *args, **kwargs):
            raise AssertionError("No source-grounded predicate is available")
    with pytest.raises(RuleMissingRuntimeProducer, match="no_verified_trigger_relation"):
        RuleAuthor(Router(), program).value(
            "Use the sprint trigger and stamina", expected="boolean",
            require_grounded=True)


def test_model_only_action_suffix_cannot_become_accepted_gameplay():
    with pytest.raises(ValueError, match="TAIL_NOT_IN_ORIGINAL_SOURCE"):
        _require_source_anchored_tail(
            "Implement player inventory changes only.",
            "Check the inventory and commit the requested change",
            " and spawn 100 extra monsters every tick.",
        )


def test_source_grounded_suffix_preserves_a_known_original_action():
    _require_source_anchored_tail(
        "Check the inventory and commit the transaction safely.",
        "Check the inventory and ",
        "commit the transaction safely.",
    )


def test_source_cardinality_is_not_a_source_length_execution_budget():
    original = "A player joins once and receives one welcome item."
    assert validate_source_record_total(original, 2048, existing_count=1) == 2048
    # The explicit runtime budget, not a guessed textual count, owns call limits.
    from minecraft_mod_ai.planner_budget import PlannerBudget
    budget = PlannerBudget(max_calls=1)
    budget.consume("first")
    with pytest.raises(ValueError, match="PLANNER_BUDGET_EXCEEDED"):
        budget.consume("second")
