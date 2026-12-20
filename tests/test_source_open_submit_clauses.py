"""Source-bound independent physical and UI activation regression."""
from copy import deepcopy

import pytest

from minecraft_mod_ai.source_occurrence_integrity import (
    occurrence_family, inspected_event_matches_original,
)
from minecraft_mod_ai.source_interaction_partition import (
    partition_candidates, apply_partition, validate_partition_rows,
)
from minecraft_mod_ai.typed_action_authoring import _selected_action_arguments
from minecraft_mod_ai.source_open_submit_clauses import effect_partition


def interaction(noun="route"):
    return {
        "source_requirement_id": "feature",
        "trigger": ("Player right-clicks a terminal block while holding an access item, "
                    "opening the control screen. The screen shows a Confirm button."),
        "server_action": {
            "intent": ("The server validates access before sending an open-screen packet. "
                       f"When the player confirms a {noun} selection on the ControlScreen, "
                       "the server validates the selected entry and deducts its cost. "
                       "If validation fails, rollback."),
            "inputs": [],
        },
        "client_feedback": "Show the actual result.",
    }


@pytest.mark.parametrize("noun", ["route", "upgrade", "entry", "blueprint", "recipe"])
def test_distinct_activation_effect_partition(noun):
    row = interaction(noun)
    assert occurrence_family(row) == "block_use"
    clauses, native, opening, submit = partition_candidates(row)
    assert (native, opening, submit) == (["0"], ["1"], ["2"])
    parts = apply_partition(row, {"decision": "partition", "native": "0", "opening": "1",
                                  "submission": "2", "input": ""})
    assert row == interaction(noun)
    assert occurrence_family(parts[0]) == "block_use"
    assert occurrence_family(parts[1]) is None
    assert "deducts its cost" not in parts[0]["server_action"]["intent"]
    assert "validates access" in parts[0]["server_action"]["intent"]
    assert "deducts its cost" in parts[1]["server_action"]["intent"]
    assert "rollback" in parts[1]["server_action"]["intent"]
    assert _selected_action_arguments(parts[1]) == ["selected_" + noun + "_id"]
    validate_partition_rows(parts)
    broken = deepcopy(parts)
    broken[1]["server_action"]["intent"] += " Unrelated mutation."
    with pytest.raises(ValueError, match="ROW_DRIFT"):
        validate_partition_rows(broken)


def test_no_split_of_independent_native_mutation_or_ui_description():
    row = interaction()
    original = row["server_action"]["intent"]
    for altered in (
        "The server consumes an item. " + original,
        original.replace("When the player confirms", "If the server finds"),
        original + " When the player confirms another selection on the screen, do another operation.",
    ):
        row["server_action"]["intent"] = altered
        assert effect_partition(row, occurrence_family) is None
    for trigger in (
        "Player clicks a button after interacting with a block",
        "Player confirms a selection on the screen after right-clicking a block",
        "Player right-clicks the menu button on a block",
    ):
        assert occurrence_family(trigger) is None


def test_modern_block_use_abi_has_distinct_item_port():
    owner = "net.fabricmc.fabric.api.event.player.BlockEvents"
    common = ["net.minecraft.world.level.block.state.BlockState",
              "net.minecraft.world.level.Level", "net.minecraft.core.BlockPos",
              "net.minecraft.world.entity.player.Player"]
    hit = "net.minecraft.world.phys.BlockHitResult"
    event = {"event_id": owner + "#USE_ITEM_ON", "method": "useItemOn",
             "parameters": ["net.minecraft.world.item.ItemStack", *common,
                            "net.minecraft.world.InteractionHand", hit],
             "return_type": "net.minecraft.world.InteractionResult"}
    b = {"trigger": interaction()["trigger"]}
    assert inspected_event_matches_original(b, event)
    assert not inspected_event_matches_original(b, {**event, "parameters": common})
    empty = {**event, "event_id": owner + "#USE_WITHOUT_ITEM", "method": "useWithoutItem",
             "parameters": [*common, hit]}
    assert not inspected_event_matches_original(b, empty)
    assert inspected_event_matches_original({"trigger": "Player right-clicks a terminal block"}, empty)


def test_server_receive_boundary_preserves_every_client_operand():
    from minecraft_mod_ai.source_open_submit_clauses import client_receive_operands
    from minecraft_mod_ai.typed_action_authoring import _received_selection_fields
    row = {
        "source_requirement_id": "feature",
        "trigger": ("Player right-clicks a placed device block while holding a component, "
                    "or executes /command:open_device to force-open the DeviceScreen. "
                    "The UI refreshes automatically when the device changes."),
        "server_action": {"intent": (
            "On receiving the selected entry_id and inventory slot array from the client, "
            "the server checks every selection and consumes input only after validation. "
            "On failure restore the original inventory."), "inputs": []},
        "client_feedback": "Show the real outcome.",
    }
    clauses, native, opening, submit = partition_candidates(row)
    assert (native, opening, submit) == (["0"], ["1"], ["2"])
    parts = apply_partition(row, {"decision": "partition", "native": "0",
                                  "opening": "1", "submission": "2", "input": ""})
    assert occurrence_family(parts[0]) == "block_use"
    assert occurrence_family(parts[1]) is None
    assert "consumes input" not in parts[0]["server_action"]["intent"]
    assert "consumes input" in parts[1]["server_action"]["intent"]
    assert "open_device" in parts[0]["server_action"]["intent"]
    assert "refreshes automatically" in parts[0]["server_action"]["intent"]
    assert _selected_action_arguments(parts[1]) == ["entry_id", "inventory_slot_array"]
    fields = _received_selection_fields(parts[1])
    assert fields[0]["type"] == "string"
    assert fields[1]["type"] == "string" and fields[1]["encoding"] == "selection_tokens"
    validate_partition_rows(parts)
    assert client_receive_operands("On receiving an unknown phrase from the client") == []
    broken = deepcopy(row)
    broken["server_action"]["intent"] = "The server consumes input. " + row["server_action"]["intent"]
    assert effect_partition(broken, occurrence_family) is None


def test_inventory_submission_is_not_an_arbitrary_text_collection():
    from minecraft_mod_ai.typed_action_authoring import _received_selection_fields
    row = {
        "source_requirement_id": "feature",
        "trigger": "Player right-clicks a device block, opening the ControlScreen.",
        "server_action": {"intent": ("On receiving the selected output_id and inventory slot array from the client, "
                       "the server consumes the selected items from inventory and gives the output."),
                          "inputs": []},
        "client_feedback": "Show the result.",
    }
    parts = apply_partition(row, {"decision": "partition", "native": "0",
                                  "opening": "1", "submission": "2", "input": ""})
    fields = _received_selection_fields(parts[1])
    assert fields[1]["encoding"] == "inventory_slots"
    assert fields[0]["name"] == "output_id"
    validate_partition_rows(parts)


def test_exact_partition_migrates_saved_plan_without_model_transport():
    from minecraft_mod_ai.source_interaction_partition import partition_interactions
    row = {
        "source_requirement_id": "feature",
        "trigger": "Player right-clicks a device block, opening the ControlScreen.",
        "server_action": {"intent": (
            "On receiving the selected output_id and inventory slot array from the client, "
            "the server consumes selected items from inventory and gives the output."),
            "inputs": []},
        "client_feedback": "Show the result.",
    }
    sections = {"resources_and_ui": {"specification": {"interactions": [row]}}}
    migrated = partition_interactions(None, sections, {"feature"}, exact_only=True)
    parts = migrated["resources_and_ui"]["specification"]["interactions"]
    assert len(parts) == 2
    assert len(sections["resources_and_ui"]["specification"]["interactions"]) == 1
    validate_partition_rows(parts)
    assert partition_interactions(None, migrated, {"feature"}, exact_only=True) is migrated


def test_confirmation_inherits_the_opening_surface_and_target():
    from minecraft_mod_ai.source_ui_actions import source_ui_callback

    row = interaction()
    row["trigger"] = "Player right-clicks a terminal block; the server opens the control screen."
    row["server_action"]["intent"] = (
        "On screen open the server lists available entries. "
        "When the player confirms a route selection, the server consumes fuel.")
    opening, submit = apply_partition(row, {"decision": "partition", "native": "0",
                                          "opening": "1", "submission": "2", "input": ""})
    assert "consumes fuel" not in opening["server_action"]["intent"]
    assert _selected_action_arguments(submit) == ["selected_route_id"]
    submit["server_action"]["inputs"] = [{"name": "selected_route_id", "type": "string",
                                          "max_length": 64, "label": "Route", "choices": []}]
    abi = source_ui_callback(submit, package="demo")
    assert abi["parameter_names"] == ["source", "input_0", "targetPos"]
