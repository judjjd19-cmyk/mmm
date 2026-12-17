"""Native world actions never become synthetic UI commands."""
from copy import deepcopy
from dataclasses import dataclass
import pytest

from minecraft_mod_ai.construction_planner import author_behavior_requirements
from minecraft_mod_ai.host_action_occurrence import select_original_player_action
from minecraft_mod_ai.request_runtime_records import (
    ensure_native_interaction_owners, owner_records, owned_record_refs,
)
from minecraft_mod_ai.source_occurrence_integrity import (
    compatible_inspected_events, occurrence_family,
)
from minecraft_mod_ai.source_ui_actions import (
    action_record_identity, deferred_ui_interactions, native_interactions,
    native_interaction_coverage_refs, source_ui_callback, source_ui_capabilities,
)
from minecraft_mod_ai.source_ui_state_planning import (
    PLAN_KEY, bind_source_ui_behavior_scope, finalize_source_ui_behavior_scope,
    planned_ui_events, validate_native_interaction_owners,
)
from minecraft_mod_ai.authored_ui_action_bindings import _mutating_ui_actions


@dataclass
class Plan:
    request_scope: dict
    structured_sections: dict
    content_design: dict


def fixture(trigger="Player right-clicks a cooking station block while holding harvested seasonal crops"):
    source = "계절마다 작물을 요리하는 모드를 만들어줘."
    record = {"source_requirement_id": "r", "trigger": trigger,
              "server_action": {"intent": "Consume the crop and produce food", "inputs": []},
              "client_feedback": "Show the resulting food and update the held stack"}
    row = {"behavior_id": "cook", "requirement_id": "r", "intent": "Cook food",
           "source_quote": source, "trigger": "Player starts cooking at the station",
           "effects": "Consume the crop and produce food",
           "state_reads": [], "state_writes": [], "source_status": "grounded"}
    scope = {"requested_prompt": source,
             "requirements": [{"requirement_id": "r", "statement": "Cook seasonal food",
                               "source_span": {"text": source, "start": 0, "end": len(source)}}],
             "behavior_requirements": [row]}
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
    sections = {
        name: {"specification": {**{key: [] for key in DETAIL_RECORDS[name]},
                                  "inapplicable_concerns": []},
               "constraint_evidence_refs": []}
        for name in ("resources_and_ui", "state_model")
    }
    sections["resources_and_ui"]["specification"]["interactions"] = [record]
    return Plan(scope, sections, {"_request_runtime_owners": []}), record


class Router:
    def generate_structured_data(self, role, messages, *, data_name, parameters):
        if data_name == "native_interaction_occurrence_owner":
            assert "cook" in parameters["properties"]["choice"]["enum"]
            return {"choice": "cook"}
        if data_name == "source_ui_clause_dependencies":
            return {"dependencies": []}
        raise AssertionError(data_name)


@pytest.mark.parametrize("trigger", [
    "Player right-clicks a tilled farmland block while holding a seed, or right-clicks a fully grown crop to harvest it",
    "Player right-clicks a cooking station block while holding harvested seasonal crops; client sends a packet",
    "Player interacts with the target block",
    "플레이어가 블록을 우클릭한다",
])
def test_native_use_not_block_break_or_command(trigger):
    row = {"behavior_id": "world", "trigger": trigger}
    use = {"event_id": "net.fabricmc.fabric.api.event.player.UseBlockCallback#EVENT"}
    destroy = {"event_id": "net.fabricmc.fabric.api.event.player.PlayerBlockBreakEvents#AFTER"}
    ui = {"event_id": "demo.AuthoredSourceActions#EVENT_123", "provenance": "host_source_ui_action"}
    assert occurrence_family(row) == "block_use"
    assert compatible_inspected_events(row, [destroy, ui, use]) == [use]
    assert select_original_player_action(row) is None


def test_explicit_ui_control_is_not_a_native_world_interaction():
    plan, record = fixture("Player clicks a GUI button to sell harvested ore blocks")
    assert occurrence_family(record) is None
    assert native_interactions(plan.structured_sections) == []
    assert deferred_ui_interactions(plan.structured_sections) == [record]
    assert source_ui_callback(record, package="demo")["parameters"] == [
        "net.minecraft.commands.CommandSourceStack"]


def test_native_record_is_source_owned_and_never_promoted_to_command():
    plan, record = fixture()
    assert native_interactions(plan.structured_sections) == [record]
    assert not deferred_ui_interactions(plan.structured_sections)
    assert not _mutating_ui_actions(plan.structured_sections)
    assert source_ui_capabilities({}, plan.structured_sections) == {}
    with pytest.raises(ValueError, match="SOURCE_NATIVE_OCCURRENCE_UI_SUBSTITUTION"):
        source_ui_callback(record, package="demo")
    migrated = ensure_native_interaction_owners(plan)
    owners = migrated.content_design["_request_runtime_owners"]
    assert owned_record_refs(plan.structured_sections, owners) == {
        "resources_and_ui.interactions[0]"}
    assert owner_records(plan.structured_sections, owners, "r")[0]["record"] == record
    assert native_interaction_coverage_refs(plan.structured_sections, owners) == {
        "resources_and_ui.interactions"}
    assert ensure_native_interaction_owners(migrated) is migrated


def test_native_record_keeps_original_quote_and_one_native_behavior_owner():
    plan, record = fixture()
    bound = bind_source_ui_behavior_scope(Router(), plan, package="demo")
    key = action_record_identity(record)
    rows = bound.request_scope["behavior_requirements"]
    assert len(rows) == 1
    assert rows[0]["behavior_id"] == "cook"
    assert rows[0]["source_quote"] == plan.request_scope["requested_prompt"]
    assert rows[0]["trigger"] == record["trigger"]
    receipt = bound.request_scope[PLAN_KEY][key]
    assert receipt["occurrence"]["family"] == "block_use"
    assert "event" not in receipt
    assert planned_ui_events(bound.request_scope) == {}
    bound = finalize_source_ui_behavior_scope(bound, package="demo")
    validate_native_interaction_owners(bound, package="demo")
    admitted = author_behavior_requirements(bound.request_scope, None)
    assert admitted[0].trigger == record["trigger"]
    assert bind_source_ui_behavior_scope(Router(), bound, package="demo") is bound
    stale = deepcopy(bound)
    stale.request_scope["behavior_requirements"][0]["event_binding"] = "demo.AuthoredSourceActions#EVENT_123"
    with pytest.raises(ValueError, match="NATIVE_INTERACTION_OWNER_DRIFT"):
        validate_native_interaction_owners(stale, package="demo")


def test_old_source_ui_receipt_recovers_as_native_action_without_losing_original_behavior():
    from minecraft_mod_ai import source_ui_actions
    from minecraft_mod_ai.construction_direct_writer import _digest
    plan, record = fixture()
    key = action_record_identity(record)
    # Build the precise legacy receipt using the old ABI constructor, not
    # the new source_ui_callback gate, which must refuse this operation.
    event = {**source_ui_actions._source_ui_event_abi(key, [], "demo"),
             "action_id": key, "source_requirement_id": "r",
             "trigger": record["trigger"], "inputs": []}
    old_owner = "source_ui." + key
    plan.request_scope["behavior_requirements"].append({
        "behavior_id": old_owner, "requirement_id": "r", "source_quote": record["trigger"],
        "trigger": record["trigger"], "intent": record["server_action"]["intent"],
        "effects": record["server_action"]["intent"], "state_reads": [], "state_writes": [],
        "source_status": "grounded"})
    plan.request_scope[PLAN_KEY] = {key: {
        "event": event, "record_sha256": _digest(record), "behavior_id": old_owner,
        "dependency_schema": "mmm/ui-state-source-clause-v5", "decisions": []}}
    bound = bind_source_ui_behavior_scope(Router(), plan, package="demo")
    assert [row["behavior_id"] for row in bound.request_scope["behavior_requirements"]] == ["cook"]
    assert "event" not in bound.request_scope[PLAN_KEY][key]
    assert planned_ui_events(bound.request_scope) == {}

def test_saved_command_binding_is_removed_but_unrelated_host_function_survives():
    from minecraft_mod_ai.authored_plan import AuthoredPlan
    from minecraft_mod_ai.typed_action_authoring import migrate_ui_action_plan
    from minecraft_mod_ai.source_ui_actions import _source_ui_delegate_body

    plan, record = fixture()
    key = action_record_identity(record)
    command = {"id": "ui_" + key, "parameters": [{"name": "source", "type": "object"}],
               "return_type": "int", "covers": ["resources_and_ui.interactions"],
               "body": _source_ui_delegate_body(key, [])}
    unrelated = {"id": "unrelated", "parameters": [], "return_type": "void",
                 "body": [], "covers": []}
    binding = {"event": "command", "function": command["id"], "entry_point_index": 0,
               "config": {"literal": "mmm_ui_" + key.removeprefix("action_"),
                          "permission_level": 0, "action": {
                              "id": key, "label": record["server_action"]["intent"], "inputs": []}}}
    ir = {"schema_version": "mmm/typed-plan-ir-v1", "source_sha256": "b" * 64,
          "functions": [unrelated, command], "event_bindings": [binding],
          "initialize": [], "platform_modules": []}
    saved = AuthoredPlan(plan.request_scope["requested_prompt"], "Approved",
                         structured_sections=plan.structured_sections,
                         request_scope=plan.request_scope, content_design=plan.content_design,
                         typed_plan_ir=ir)
    migrated = migrate_ui_action_plan(None, saved, minecraft_version="26.2")
    assert migrated.typed_plan_ir["event_bindings"] == []
    assert migrated.typed_plan_ir["functions"] == [unrelated]
    assert saved.typed_plan_ir["event_bindings"] == [binding]
    assert migrated.structured_sections == saved.structured_sections
    assert migrate_ui_action_plan(None, migrated, minecraft_version="26.2") is migrated


def test_old_native_prose_and_promoted_metadata_have_same_identity():
    from minecraft_mod_ai.typed_action_authoring import promote_action_sections

    plan, record = fixture()
    original = action_record_identity(record)
    record["server_action"] = record["server_action"]["intent"]
    assert action_record_identity(record) == original
    promoted = promote_action_sections(None, plan.structured_sections, minecraft_version="26.2")
    assert native_interactions(promoted)[0]["server_action"]["inputs"] == []
    assert action_record_identity(native_interactions(promoted)[0]) == original


@pytest.mark.parametrize("trigger", [
    "Player selects a seed item from inventory while standing on or targeting a tilled soil tile, "
    "then activates (clicks/taps) the tile to plant.",
    "The player selects a tool from inventory while targeting a block and activates (clicks/taps) that block.",
    "Player chooses a wrench from the hotbar and then taps on the placed block.",
])
def test_equipping_then_using_world_target_has_only_one_native_owner(trigger):
    plan, record = fixture(trigger)
    assert native_interactions(plan.structured_sections) == [record]
    assert deferred_ui_interactions(plan.structured_sections) == []
    bound = bind_source_ui_behavior_scope(Router(), plan, package="demo")
    row, = bound.request_scope["behavior_requirements"]
    assert row["trigger"] == trigger
    assert not planned_ui_events(bound.request_scope)
    receipt = bound.request_scope[PLAN_KEY][action_record_identity(record)]
    assert receipt["occurrence"]["family"] == "block_use"
    validate_native_interaction_owners(finalize_source_ui_behavior_scope(bound, package="demo"), package="demo")


@pytest.mark.parametrize("trigger", [
    "Player selects a tool from inventory while targeting the block.",
    "Player selects an item from inventory, then activates the tile button.",
    "Player selects an item from inventory, then clicks a button to update the block.",
    "Player taps a tile in the crafting menu.",
    "Player activates the tile on the inventory screen.",
    "Player selects an inventory slot while targeting a block, then activates that block.",
    "The server activates a block automatically.",
    "Player confirms a choice in the menu after tapping a tile.",
])
def test_activation_needs_a_physical_target_not_ui_or_guard(trigger):
    assert occurrence_family({"trigger": trigger, "effects": "Activate the block"}) is None


def test_selecting_an_item_does_not_turn_attack_into_use():
    assert occurrence_family("Player equips a tool and left-clicks the block.") == "block_attack"
