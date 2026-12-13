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
