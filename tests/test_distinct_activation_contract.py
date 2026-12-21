"""Independent native input ports and submitted actions retain causal ownership."""
from minecraft_mod_ai.compound_runtime_interactions import project_runtime_interaction
from minecraft_mod_ai.source_occurrence_integrity import (
    occurrence_family, inspected_event_matches_original,
)
from minecraft_mod_ai.source_open_submit_clauses import effect_partition


def test_native_attack_and_use_are_separate_source_effects():
    record = {"source_requirement_id": "r",
              "trigger": ("Player left-clicks a storage tile (insert action) or "
                          "right-clicks a storage block (extract action); "
                          "day transition fires automatically."),
              "server_action": ("On insert: Reserve the selected item. "
                                "On extract: Return the stored item. "
                                "On day transition: Advance the timer."),
              "client_feedback": ""}
    parts = project_runtime_interaction(record)
    assert len(parts) == 3
    assert [occurrence_family(x) for x in parts] == ["block_attack", "block_use", None]
    assert [x["server_action"] for x in parts] == [
        "On insert: Reserve the selected item.",
        "On extract: Return the stored item.",
        "On day transition: Advance the timer."]
    attack = {"event_id": "net.fabricmc.fabric.api.event.player.AttackBlockCallback#EVENT",
              "method": "interact", "parameters": [
                  "net.minecraft.world.entity.player.Player", "net.minecraft.world.level.Level",
                  "net.minecraft.world.InteractionHand", "net.minecraft.core.BlockPos",
                  "net.minecraft.core.Direction"],
              "return_type": "net.minecraft.world.InteractionResult"}
    assert inspected_event_matches_original(parts[0], attack)
    assert not inspected_event_matches_original(parts[1], attack)
    assert not inspected_event_matches_original(parts[0], {**attack, "parameters": []})


def test_submit_packet_can_refer_to_previously_opened_surface():
    record = {"trigger": "Player right-clicks a terminal block, opening the TerminalScreen.",
              "server_action": ("Upon receiving the open-screen packet, the server sends the "
                                "allowed choices. When the player confirms a route selection "
                                "(submit_route_packet), the server consumes the selected ticket. "
                                "On failure return the ticket.")}
    result = effect_partition(record, occurrence_family)
    assert result is not None
    assert "consumes" not in result["opening_effect"]
    assert result["submission_effect"].endswith("On failure return the ticket.")
    # An explicit confirmation of the selected route supplies its own operand.
    selection = record["server_action"].replace(" (submit_route_packet)", "")
    selected = effect_partition({**record, "server_action": selection}, occurrence_family)
    assert selected["selection_operand"] == "selected_route_id"
    assert selected["submission_effect"] == result["submission_effect"]
    assert effect_partition({**record, "server_action": selection.replace(
        "When the player confirms a route selection", "When the player views the choices")},
        occurrence_family) is None
