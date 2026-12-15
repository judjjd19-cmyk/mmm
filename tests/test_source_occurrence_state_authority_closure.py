"""Regression proofs for source-bound stage and state owner reconciliation."""
import json
from copy import deepcopy
from dataclasses import replace

import pytest

from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.source_interaction_partition import (
    PARTITION, partition_interactions, needs_exact_interaction_partition, validate_partition_rows,
)
from minecraft_mod_ai.source_open_submit_clauses import effect_partition
from minecraft_mod_ai.source_occurrence_integrity import occurrence_family
from minecraft_mod_ai.typed_action_authoring import _received_selection_fields
from minecraft_mod_ai.source_opening_stage_projection import project_opening_behavior_stages
from minecraft_mod_ai.native_inventory_plan import _inventory_write_port, _read_only_openers
from minecraft_mod_ai.source_ui_actions import action_record_identity
from minecraft_mod_ai.source_state_producer_authority import (
    KEY, reconcile_source_state_producer_owners, validate_source_state_producer_owners,
    project_retired_player_alias_reads,
)
from minecraft_mod_ai.block_instance_sampling_plan import (
    KEY as SAMPLING, _group_receipt, validate_sampling_state_owners,
)


def interaction():
    return {
        "source_requirement_id": "consumer",
        "trigger": ("Player right-clicks a placed Work Station block while holding an item, "
                    "or issues the command open_work_ui targeting that station instance."),
        "server_action": {"intent": (
            "WorkStation queries WorkRegistry.resolveAvailableJobs(playerInventory, phase). "
            "If the returned list is non-empty, the server sends a JobListPayload containing "
            "the ordered list of available job identifiers to the interacting client. "
            "Upon client job-selection confirmation, the server executes "
            "WorkRegistry.consumeAndProduce(selectedJob, playerInventory), which decrements "
            "ingredient stack counts and inserts an output item into the player's inventory."),
            "inputs": []},
        "client_feedback": (
            "On successful interaction, the client opens a WorkStationScreen overlay "
            "showing only jobs returned by the server in JobListPayload. "
            "On successful submission, the output appears in inventory."),
    }


def split():
    sections = {"resources_and_ui": {"specification": {"interactions": [interaction()]}}}
    assert needs_exact_interaction_partition(sections)
    result = partition_interactions(None, sections, {"consumer"}, exact_only=True)
    rows = result["resources_and_ui"]["specification"]["interactions"]
    validate_partition_rows(rows)
    return rows


def test_outbound_selection_separates_effects_and_materializes_string_id():
    opening, submit = split()
    assert opening[PARTITION]["part"] == "open"
    assert "consumeAndProduce" not in opening["server_action"]["intent"]
    assert "consumeAndProduce" in submit["server_action"]["intent"]
    assert "open_work_ui" in opening["trigger"]
    assert submit[PARTITION]["input"] == "selected_job_id"
    assert [(f["name"], f["type"]) for f in _received_selection_fields(submit)] == [
        ("selected_job_id", "string")]
    assert json.loads(opening[PARTITION]["original_json"]) == interaction()


@pytest.mark.parametrize("change", ["wrong_payload", "early_mutation", "wrong_argument", "missing_confirmation"])
def test_outbound_split_requires_complete_source_evidence(change):
    row = interaction()
    if change == "wrong_payload":
        row["client_feedback"] = row["client_feedback"].replace("JobListPayload", "OtherPayload")
    elif change == "early_mutation":
        row["server_action"]["intent"] = "The server consumes one item. " + row["server_action"]["intent"]
    elif change == "wrong_argument":
        row["server_action"]["intent"] = row["server_action"]["intent"].replace("selectedJob", "selectedOther")
    else:
        row["server_action"]["intent"] = row["server_action"]["intent"].replace(
            "Upon client job-selection confirmation, ", "")
    assert effect_partition(row, occurrence_family) is None


def test_native_and_command_baselines_do_not_retain_submitted_effect():
    opening, submit = split()
    before, after = interaction()["server_action"]["intent"].split(
        "Upon client job-selection confirmation, ")
    baselines = [{"behavior_id": "native", "requirement_id": "consumer",
                  "trigger": "Player right-clicks a placed Work Station block",
                  "effects": before + "On client job-selection confirmation, " + after,
                  "state_reads": ["phase"], "state_writes": []},
                 {"behavior_id": "command", "requirement_id": "consumer",
                  "trigger": "The player issues the command open_work_ui targeting a station",
                  "effects": before + "On client job-selection confirmation, " + after,
                  "state_reads": ["phase"], "state_writes": []}]
    scope = {"behavior_requirements": deepcopy(baselines)}
    project_opening_behavior_stages(scope, {"open": opening, "submit": submit})
    for row in scope["behavior_requirements"]:
        assert "consumeAndProduce" not in row["effects"]
        assert row["state_reads"] == ["phase"]
    assert {p["original_behavior"]["behavior_id"] for p in
            scope["source_opening_stage_projections"].values()} == {"native", "command"}
    plan = AuthoredPlan("request", "design", structured_sections={
        "resources_and_ui": {"specification": {"interactions": [opening, submit]}}},
        request_scope={"source_ui_behavior_plan": {
            action_record_identity(opening): {"behavior_id": "native"}}})
    assert _read_only_openers(plan) == {"native"}


def test_inventory_alias_needs_exact_native_port_binding():
    name = "player inventory item stack contents (native observation of at least one eligible item)"
    binding = {"original_name": name, "observation": name, "binding": "world_state",
               "semantic_status": "host_native_runtime_owner"}
    assert _inventory_write_port(name, {name: binding}) == "player.inventory"
    assert _inventory_write_port(name, {}) == name
    for other in ("player inventory capacity", "entity inventory item stack contents",
                  "player inventory item stack contents (native observation of X) permissions"):
        assert _inventory_write_port(other, {other: {**binding, "original_name": other,
                                                    "observation": other}}) == other


def owner_plan():
    variable = {"name": "phase", "owner": "player", "type": "string",
                "unit": "unitless", "default": "one", "domain": "one|two"}
    state = {"variables": [variable, {"name": "progress", "owner": "block",
        "type": "int", "unit": "unitless", "default": "0", "domain": "non-negative"}],
        "updates": [{"trigger": "On phase transition event", "owner": "PhaseProducer",
                     "source_requirement_id": "producer",
                     "mutation": [{"target": "phase", "operator": "=", "value": {
                         "kind": "enum_cycle", "state": {"kind": "state_ref", "name": "phase"},
                         "values": ["one", "two"]}}]}]}
    sections = {"state_model": {"specification": state},
                "persistence": {"specification": {"stored_state": [
                    {"state": "phase: string", "owner": "PhaseProducer",
                     "scope": "Per-server-world instance.", "source_requirement_id": "producer"},
                    {"state": "phase", "owner": "player", "scope": "Player persistent state.",
                     "source_requirement_id": "consumer"}]}},
                "integration": {"specification": {"entry_points": [
                    {"owner": "Reader", "trigger": "read",
                     "boundary": "Reader depends on PhaseProducer (phase); no reverse dependency.",
                     "source_requirement_id": "consumer"}]}}}
    return AuthoredPlan("request", "design", structured_sections=sections,
                        typed_plan_ir={"old": True}, content_design={"_request_runtime_owners": [1]},
                        request_scope={"requirements": [{"requirement_id": "producer"},
                                                        {"requirement_id": "consumer"}]})


def test_owner_proof_invalidates_consumer_abi_and_preserves_source():
    old = owner_plan()
    new = reconcile_source_state_producer_owners(old)
    assert old.structured_sections["state_model"]["specification"]["variables"][0]["owner"] == "player"
    assert new.structured_sections["state_model"]["specification"]["variables"][0]["owner"] == "world"
    assert new.structured_sections["persistence"] == old.structured_sections["persistence"]
    assert not new.typed_plan_ir and "_request_runtime_owners" not in new.content_design
    assert new.request_scope[KEY]["phase"]["resolved_owner"] == "world"
    assert reconcile_source_state_producer_owners(new) is new
    read = {"behavior_id": "reader", "requirement_id": "consumer",
            "state_reads": ["player.phase"], "runtime_state_reads": ["player:phase"],
            "state_writes": []}
    rebound = project_retired_player_alias_reads(replace(new, request_scope={
        **new.request_scope, "behavior_requirements": [read]}))
    assert rebound.request_scope["behavior_requirements"][0]["state_reads"] == ["phase"]
    assert rebound.request_scope["behavior_requirements"][0]["runtime_state_reads"] == []
    changed = deepcopy(new.structured_sections)
    changed["persistence"]["specification"]["stored_state"][0]["scope"] = "per player"
    with pytest.raises(ValueError, match="EVIDENCE_DRIFT"):
        validate_source_state_producer_owners(replace(new, structured_sections=changed))


def test_independent_player_writer_is_not_globalized():
    plan = owner_plan()
    sections = deepcopy(plan.structured_sections)
    sections["state_model"]["specification"]["updates"].append(
        {"owner": "player", "source_requirement_id": "consumer",
         "mutation": [{"target": "phase", "operator": "=", "value": {"kind": "literal", "value": "one"}}]})
    independent = replace(plan, structured_sections=sections)
    assert reconcile_source_state_producer_owners(independent) is independent


def test_sampling_receiver_owner_preflight_checks_actual_ports():
    base = owner_plan()
    behavior = {"behavior_id": "tick", "requirement_id": "producer",
                "trigger": "On each world tick", "intent": "advance", "source_quote": "request",
                "effects": "advance progress", "state_reads": ["phase"], "state_writes": ["progress"]}
    def sampled(plan):
        return replace(plan, request_scope={**plan.request_scope,
            "behavior_requirements": [behavior], SAMPLING: {"tick": _group_receipt(behavior, ["block"])}})
    with pytest.raises(ValueError, match="STATE_OWNER_UNSATISFIED.*phase"):
        validate_sampling_state_owners(sampled(base))
    validate_sampling_state_owners(sampled(reconcile_source_state_producer_owners(base)))
