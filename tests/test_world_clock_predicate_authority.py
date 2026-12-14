"""Counterexamples derived from archived worksheet type and owner conflicts."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from minecraft_mod_ai.state_source_draft_repair import (
    SOURCE_DRAFT, predicate_context_write_conflicts,
    has_predicate_context_write_conflict, repair_source_state_drafts,
)
from minecraft_mod_ai.structured_state_runtime import StateSymbolTable
from minecraft_mod_ai import clock_owned_state as clock


def test_predicate_context_does_not_grant_scalar_write_permission():
    variable = {"name": "mode", "owner": "world", "type": "string",
                "unit": "unitless", "default": "a", "domain": "a | b"}
    guard = {"kind": "and", "terms": [
        {"kind": "context_ref", "name": "ready"},
        {"kind": "context_ref", "name": "allowed"}]}
    mutation = [{"target": "mode", "operator": "=",
                 "value": {"kind": "context_ref", "name": "ready"}}]
    row = {"source_requirement_id": "r", "trigger": "submit request",
           "from_state": "idle", "to_state": "done",
           "guard": guard, "mutation": mutation}
    sections = {"state_model": {"specification": {
        "variables": [variable], "transitions": [row]}},
        "behavior_contract": {"specification": {"outputs": [
            {"source_requirement_id": "r", "side_effect": "submit request"}]}}}
    scope = {"requirements": [{"requirement_id": "r", "statement": "submit request"}]}
    before = deepcopy(sections)
    assert has_predicate_context_write_conflict(sections)
    assert predicate_context_write_conflicts(row, StateSymbolTable([variable])) == {
        0: ("mode", "ready")}
    repaired = repair_source_state_drafts(sections, scope)
    marker = repaired["state_model"]["specification"]["transitions"][0][SOURCE_DRAFT]
    assert marker["required_state_writes"] == []
    assert marker["rejected_mutation"] == mutation
    assert not has_predicate_context_write_conflict(repaired)
    assert sections == before
    assert repair_source_state_drafts(repaired, scope) is repaired


def test_compare_operands_are_not_automatically_boolean_and_real_writes_survive():
    variable = {"name": "mode", "type": "string"}
    symbols = StateSymbolTable([variable])
    row = {"guard": {"kind": "compare", "op": "==",
                    "left": {"kind": "context_ref", "name": "selected"},
                    "right": {"kind": "literal", "value": "a"}},
           "mutation": [{"target": "mode", "operator": "=",
                         "value": {"kind": "context_ref", "name": "selected"}}]}
    assert predicate_context_write_conflicts(row, symbols) == {}


def test_world_owner_is_a_candidate_not_automatic_clock_admission():
    variable = {"name": "phase", "owner": "world", "type": "string",
                "unit": "unitless", "default": "a", "domain": "a | b"}
    stored = {"state": "phase is reconstructed from saved elapsed world time",
              "scope": "one shared save", "source_requirement_id": "r"}
    sections = {"state_model": {"specification": {"variables": [variable]}},
                "persistence": {"specification": {"stored_state": [stored]}}}
    evidence = clock._world_clock_candidate_evidence(sections, variable)
    assert evidence["kind"] == "world_clock_source_candidate"
    ref = "persistence.stored_state[0]"
    assert clock._world_witness_valid(evidence, variable, ref)
    assert not clock._world_witness_valid(evidence, variable, "persistence.stored_state[1]")
    policy = {"schema": clock.SCHEMA, "original_variable": deepcopy(variable),
              "values": ["a", "b"], "phase_days": [2, 3],
              "clock_abi": {"event_id": clock.EVENT_ID, "source_symbol_refs": ["a", "b", "c"],
                            "clock": "server.overworld().getGameTime()",
                            "day_ticks": clock.CONSTANTS + ".TICKS_PER_GAME_DAY"},
              "evidence": evidence, "evidence_sha256": clock._digest(evidence),
              "producer_witness_ref": ref, "retired_mutations": [],
              "runtime_verified": False}
    variable["owner"] = "server"
    clock.validate_policies({"phase": policy}, sections)
    assert clock.alias_is_valid("world.phase", {"state_name": "phase",
                                "clock_owner_policy": policy}, [variable])
    members, registration = clock.render_clock_lifecycle({"phase": policy}, sections)
    assert "floorMod(day, 5L)" in members
    assert "START_SERVER_TICK" in registration
    changed = deepcopy(sections)
    changed["persistence"]["specification"]["stored_state"][0]["state"] = "manual phase"
    with pytest.raises(ValueError, match="PERSISTENCE_AUTHORITY_DRIFT"):
        clock.validate_policies({"phase": policy}, changed)
