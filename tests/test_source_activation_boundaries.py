"""Source-bound counterexamples: separate activation from effect and cadence."""
from copy import deepcopy

import pytest

from minecraft_mod_ai.compound_runtime_interactions import (
    clock_unit, project_runtime_interaction, runtime_occurrence_family,
)
from minecraft_mod_ai.source_interaction_partition import (
    apply_partition, needs_exact_interaction_partition, partition_candidates,
    validate_partition_rows,
)
from minecraft_mod_ai.source_open_submit_clauses import client_receive_operands
from minecraft_mod_ai.source_ui_actions import is_native_interaction


def test_confirmed_client_payload_is_not_a_native_open_transaction():
    record = {
        "source_requirement_id": "r",
        "trigger": "Player right-clicks the ProcessingBlock while holding an item; "
                   "server validates distance and sends a payload to the client to open ProcessingScreen.",
        "server_action": {
            "intent": "On screen confirmation button press, the server receives the material list "
                      "from the client payload packet. Validate the inventory, consume materials and grant output.",
            "inputs": []},
        "client_feedback": "Show the actual result."}
    original = deepcopy(record)
    clauses, native, opening, submit = partition_candidates(record)
    assert (native, opening, submit) == (["0"], ["1"], ["2"])
    parts = apply_partition(record, {"decision": "partition", "native": "0",
                                    "opening": "1", "submission": "2", "input": ""})
    assert record == original
    assert is_native_interaction(parts[0])
    assert not is_native_interaction(parts[1])
    assert "consume materials" not in parts[0]["server_action"]["intent"]
    assert "validates distance" in parts[0]["server_action"]["intent"]
    assert parts[1]["server_action"]["intent"] == "Validate the inventory, consume materials and grant output."
    assert client_receive_operands(parts[1]["trigger"]) == [{"name": "material_list", "collection": True}]
    validate_partition_rows(parts)
    sections = {"resources_and_ui": {"specification": {"interactions": [record]}}}
    assert needs_exact_interaction_partition(sections)
    sections["resources_and_ui"]["specification"]["interactions"] = parts
    assert not needs_exact_interaction_partition(sections)


@pytest.mark.parametrize("trigger", ["On daily tick", "Each in-game day tick", "On each in-game day transition"])
def test_explicit_daily_occurrence_is_not_ordinary_tick(trigger):
    assert clock_unit(trigger) == "day"


def test_explicit_effect_headings_keep_three_independent_activations():
    row = {"source_requirement_id": "r", "trigger": "Player right-clicks a placed block holding a tool",
           "server_action": {"intent": "On setup: initialize the instance. "
                            "On daily tick: advance progress. When complete set ready. "
                            "Collecting (right-click on ready block) grants output and clears the instance.",
                             "inputs": []}, "client_feedback": ""}
    before = deepcopy(row)
    projected = project_runtime_interaction(row)
    assert row == before
    assert len(projected) == 3
    assert [runtime_occurrence_family(x) for x in projected] == [
        "block_use", "sampled_world_clock", "block_use"]
    assert "grant" not in projected[0]["server_action"]["intent"]
    assert "grant" not in projected[1]["server_action"]["intent"]
    assert "grants output" in projected[2]["server_action"]["intent"]
    assert " ".join(x["server_action"]["intent"] for x in projected) == row["server_action"]["intent"]


def test_ui_receipt_requires_nonmutating_open_and_actual_client_operand():
    from minecraft_mod_ai.source_open_submit_clauses import effect_partition
    from minecraft_mod_ai.source_occurrence_integrity import occurrence_family
    row = {"source_requirement_id": "r",
           "trigger": "Player right-clicks a block; server sends a packet to the client to open MenuScreen.",
           "server_action": {"intent": "On menu confirmation button press, the server receives the token list "
                                         "from the client packet. Validate and grant.", "inputs": []},
           "client_feedback": ""}
    assert effect_partition(row, occurrence_family) is not None
    for trigger in ("Player right-clicks a block; server consumes an item and sends a packet to the client to open MenuScreen.",
                    "Player right-clicks a block; server opens MenuScreen."):
        assert effect_partition({**row, "trigger": trigger}, occurrence_family) is None
    for intent in ("On menu confirmation button press, the server receives unknown prose from the client packet. Validate and grant.",
                   "On screen refresh, the server receives the token list from the client packet. Validate and grant."):
        assert effect_partition({**row, "server_action": {"intent": intent, "inputs": []}}, occurrence_family) is None


def test_daily_clock_consumer_keeps_daily_cadence_and_other_writes():
    from minecraft_mod_ai.authored_plan import AuthoredPlan
    from minecraft_mod_ai import clock_owned_state as clock
    from minecraft_mod_ai.source_phase_authority import KIND
    original = {"name": "phase", "owner": "world", "type": "string",
                "default": "a", "domain": "a|b"}
    trigger = "On daily tick"
    row = {"behavior_id": "b", "requirement_id": "r", "trigger": trigger,
           "effects": "Advance the instance progress.",
           "state_reads": ["phase"], "state_writes": ["phase", "progress"]}
    policy = {"original_variable": original, "evidence": {"kind": KIND,
              "clock_occurrences": [{"source_requirement_id": "r", "trigger": trigger}]}}
    plan = AuthoredPlan("test", "test", request_scope={
        clock.KEY: {"phase": policy}, "behavior_requirements": [row]})
    updated = clock.bind_clock_behavior_consumers(plan)
    current = updated.request_scope["behavior_requirements"][0]
    assert current["trigger"] == trigger
    assert current["state_reads"] == ["phase"]
    assert current["state_writes"] == ["progress"]
    assert not updated.request_scope.get("clock_behavior_delegations")
    assert not current.get("runtime_state_reads")


def test_mentions_do_not_create_false_cadence_or_receipt():
    from minecraft_mod_ai.source_activation_boundaries import confirmed_client_receive
    assert clock_unit("On every second tick") is None
    assert confirmed_client_receive("On screen confirmation label changes, the server receives the token list from the client packet. Record the data.") is None
    assert confirmed_client_receive("On screen confirmation button press, the server receives the token list from the client packet. Grant it. On receiving another_list from the client, grant the other.") is None


def test_nominal_control_confirmation_owns_server_transaction_not_opening():
    # Reproduce the source shape of the failed production without binding
    # the compiler to any particular mod, registry, control label or item.
    row = {
        "source_requirement_id": "r",
        "trigger": "The player right-clicks a placed ProcessingBlock while holding a valid item. "
                   "The interaction opens the ProcessingScreen, a two-panel interface. "
                   "A 'Process' button activates only when valid inputs are slotted.",
        "server_action": {"intent": "On Process button confirmation, the server validates the slots. "
                                    "On pass, deduct inputs, grant output, and apply cooldown.",
                          "inputs": []},
        "client_feedback": "Show the result and cooldown."}
    before = deepcopy(row)
    sections = {"resources_and_ui": {"specification": {"interactions": [row]}}}
    from minecraft_mod_ai.source_interaction_partition import partition_interactions
    assert needs_exact_interaction_partition(sections)
    migrated = partition_interactions(None, sections, {"r"}, exact_only=True)
    opened, submitted = migrated["resources_and_ui"]["specification"]["interactions"]
    assert row == before
    assert is_native_interaction(opened)
    assert not is_native_interaction(submitted)
    assert "deduct inputs" not in opened["server_action"]["intent"]
    assert "valid inputs are slotted" in opened["server_action"]["intent"]
    assert submitted["trigger"] == "On Process button confirmation"
    assert submitted["server_action"]["intent"] == row["server_action"]["intent"].split(", ", 1)[1]
    assert submitted["server_action"]["inputs"] == []
    validate_partition_rows([opened, submitted])
    assert not needs_exact_interaction_partition(migrated)
    assert partition_interactions(None, migrated, {"r"}, exact_only=True) is migrated


@pytest.mark.parametrize("intent", [
    "The server validates the slots and grants output immediately.",
    "On automatic button confirmation, the server grants output.",
    "On example button confirmation, the server grants output.",
    "On Process button confirmation, the server grants output. On Other button confirmation, the server removes output.",
    "On Process button confirmation, the server receives unknown prose from the client packet. Grant output.",
])
def test_nominal_confirmation_does_not_invent_or_collapse_submission(intent):
    from minecraft_mod_ai.source_open_submit_clauses import effect_partition
    from minecraft_mod_ai.source_occurrence_integrity import occurrence_family
    row = {"source_requirement_id": "r",
           "trigger": "Player right-clicks the ProcessingBlock. The interaction opens ProcessingScreen.",
           "server_action": {"intent": intent, "inputs": []}, "client_feedback": ""}
    assert effect_partition(row, occurrence_family) is None


def test_nominal_confirmation_does_not_move_native_mutation_to_submit():
    from minecraft_mod_ai.source_open_submit_clauses import effect_partition
    from minecraft_mod_ai.source_occurrence_integrity import occurrence_family
    row = {"source_requirement_id": "r",
           "trigger": "Player right-clicks the ProcessingBlock and consumes an item. "
                      "The interaction opens ProcessingScreen.",
           "server_action": {"intent": "On Process button confirmation, the server grants output.",
                             "inputs": []}, "client_feedback": ""}
    assert effect_partition(row, occurrence_family) is None
