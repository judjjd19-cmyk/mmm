"""Counterexamples derived from archived worksheet type and owner conflicts."""
from copy import deepcopy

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



def test_named_server_producer_candidate_includes_exact_source_not_draft_writes():
    from minecraft_mod_ai.source_phase_authority import (
        candidate_evidence, valid_witness, needs_source_review, review_identity, REVIEW, KIND,
    )
    variable = {"name": "phase", "owner": "server", "type": "string",
                "unit": "unitless", "default": "a", "domain": "a | b"}
    sections = {"state_model": {"specification": {"variables": [variable]}},
                "algorithm": {"specification": {"steps": [
                    {"operation": "sample", "output": "phase from elapsed world days",
                     "source_requirement_id": "r"},
                    {"operation": "other", "source_requirement_id": "unrelated"}]}},
                "persistence": {"specification": {"stored_state": [
                    {"state": "one shared phase", "source_requirement_id": "r"}]}}}
    evidence = candidate_evidence(sections, variable)
    assert evidence["kind"] == KIND
    assert valid_witness(evidence, "algorithm.steps[0]")
    assert not valid_witness(evidence, "algorithm.steps[1]")
    assert needs_source_review(sections, {})
    assert not needs_source_review(sections, {REVIEW: {"phase": review_identity(variable, evidence, sections)}})
    previous = review_identity(variable, evidence, sections)
    sections["state_model"]["specification"]["updates"] = [{
        "trigger": "manual request", "mutation": [{"target": "phase", "operator": "=",
                       "value": {"kind": "literal", "value": "b"}}]}]
    assert needs_source_review(sections, {REVIEW: {"phase": previous}})
    sections["algorithm"]["specification"]["steps"][0]["output"] = "phase selected manually"
    assert needs_source_review(sections, {REVIEW: {"phase": previous}})


def test_sole_producer_projects_consumer_drafts_to_read_only_without_losing_other_effects():
    from minecraft_mod_ai.source_phase_authority import KIND
    from minecraft_mod_ai.authored_plan import AuthoredPlan
    original = {"name": "phase", "owner": "world", "type": "string",
                "unit": "unitless", "default": "a", "domain": "a | b"}
    policy = {"original_variable": original, "evidence": {"kind": KIND, "clock_occurrences": []}}
    row = {"behavior_id": "consumer", "requirement_id": "r",
           "trigger": "use device", "effects": "consume input and produce output",
           "state_reads": [], "state_writes": ["world.phase", "progress"],
           "runtime_state_writes": ["phase", "inventory"]}
    plan = AuthoredPlan("use device", "approved", request_scope={
        clock.KEY: {"phase": policy}, "behavior_requirements": [row]})
    projected = clock.bind_clock_behavior_consumers(plan)
    result = projected.request_scope["behavior_requirements"][0]
    assert result["state_reads"] == ["phase"]
    assert result["state_writes"] == ["progress"]
    assert result["runtime_state_writes"] == ["inventory"]
    assert result["effects"] == row["effects"]
    assert projected.request_scope["clock_consumer_projections"]["consumer"]["phase"]["original_write_refs"] == ["phase", "world.phase"]
    assert clock.bind_clock_behavior_consumers(projected) == projected
    assert plan.request_scope["behavior_requirements"][0] == row


def test_server_producer_aliases_are_exact_and_do_not_create_player_state():
    from minecraft_mod_ai.source_phase_authority import KIND
    policy = {"original_variable": {"name": "phase", "owner": "server"},
              "evidence": {"kind": KIND}}
    assert clock._policy_aliases(policy) == {
        "phase", "server.phase", "server:phase", "world.phase", "world:phase"}


def test_post_behavior_missing_producer_rechecks_pre_behavior_keep_existing_only_without_writers():
    from minecraft_mod_ai.source_phase_authority import candidate_evidence, review_identity

    variable = {"name": "phase", "owner": "world", "type": "string",
                "unit": "unitless", "default": "a", "domain": "a | b"}
    sections = {"state_model": {"specification": {"variables": [variable]}},
                "persistence": {"specification": {"stored_state": [
                    {"state": "one shared phase", "source_requirement_id": "r"}]}}}
    evidence = candidate_evidence(sections, variable)
    reviews = {"phase": review_identity(variable, evidence, sections)}
    read_only_scope = {"behavior_requirements": [{
        "behavior_id": "consumer", "source_status": "grounded",
        "state_reads": ["phase"], "state_writes": [],
    }]}
    assert clock._skip_reviewed_source_candidate(
        reviews, variable, evidence, sections, read_only_scope,
        resolve_missing_producers=False,
    ) is True
    assert clock._skip_reviewed_source_candidate(
        reviews, variable, evidence, sections, read_only_scope,
        resolve_missing_producers=True,
    ) is False
    written_scope = {"behavior_requirements": [{
        "behavior_id": "writer", "source_status": "grounded",
        "state_reads": ["phase"], "state_writes": ["phase"],
    }]}
    assert clock._skip_reviewed_source_candidate(
        reviews, variable, evidence, sections, written_scope,
        resolve_missing_producers=True,
    ) is True
