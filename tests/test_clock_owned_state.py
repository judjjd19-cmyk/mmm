"""Named save-clock authority, exact ABI, and deterministic finite phase lowering."""
from copy import deepcopy

import pytest

from minecraft_mod_ai.clock_owned_state import (
    SERVER, LEVEL, CONSTANTS, EVENT_OWNER, EVENT_ID, EVENT_FIELD, SCHEMA,
    _evidence, _digest, inspected_clock_abi, render_clock_lifecycle, validate_policies,
    alias_is_valid,
)


def fixture():
    name = "active_phase"
    variable = {"name": name, "owner": "player", "type": "string", "domain": "alpha|beta|gamma",
                "default": "alpha", "unit": "unitless"}
    stored = {"state": "A single global scalar active_phase. Scope: per-world save, not per-player, not per-dimension.",
              "scope": "Saved world state", "source_requirement_id": "r"}
    load = {"action": "The active_phase is restored; if absent, it is recomputed from elapsed day count modulo the cycle length.",
            "source_requirement_id": "r"}
    sections = {"state_model": {"specification": {"variables": [variable], "updates": []}},
                "persistence": {"specification": {"stored_state": [stored], "load_behavior": [load]}}}
    symbols = {owner: {"kind": "CLASS", "owner": owner, "access": 1}
               for owner in (SERVER, LEVEL, CONSTANTS)}
    for owner, method, result, kind, access in (
            (SERVER, "overworld", LEVEL, "METHOD", 1), (LEVEL, "getGameTime", "long", "METHOD", 1),
            (CONSTANTS, "TICKS_PER_GAME_DAY", "int", "FIELD", 25)):
        symbols[owner + "#" + method] = {"kind": kind, "owner": owner, "name": method,
                                         "return_type": result, "parameters": [], "access": access}
    event = {"event_id": EVENT_ID, "event_owner": EVENT_OWNER, "event_field": EVENT_FIELD,
             "method": "onStartTick", "parameters": [SERVER], "return_type": "void"}
    inventory = {"symbols": symbols, "events": [event]}
    evidence = _evidence(sections, variable)
    policy = {"schema": SCHEMA, "original_variable": deepcopy(variable), "values": ["alpha", "beta", "gamma"],
              "phase_days": [3, 2, 7], "clock_abi": inspected_clock_abi(inventory),
              "evidence": evidence, "evidence_sha256": _digest(evidence), "retired_mutations": [],
              "runtime_verified": False}
    variable["owner"] = "server"
    return sections, inventory, {"active_phase": policy}


def test_live_clock_owner_and_exact_duration_lowering():
    sections, inventory, policies = fixture()
    validate_policies(policies, sections, inventory=inventory)
    members, registration = render_clock_lifecycle(policies, sections)
    assert "server.overworld().getGameTime()" in members
    assert "net.minecraft.SharedConstants.TICKS_PER_GAME_DAY" in members
    assert "floorMod(day, 12L)" in members
    assert 'if (phaseDay < 3L) return "alpha";' in members
    assert 'if (phaseDay < 5L) return "beta";' in members
    assert 'return "gamma";' in members
    assert "AuthoredStateModel.writeState_active_phase" in members
    assert "START_SERVER_TICK.register" in registration
    assert "player" not in members


def test_missing_clock_and_wrong_scope_are_rejected():
    sections, inventory, policies = fixture()
    for ref in (SERVER + "#overworld", LEVEL + "#getGameTime", CONSTANTS + "#TICKS_PER_GAME_DAY"):
        broken = deepcopy(inventory)
        del broken["symbols"][ref]
        assert inspected_clock_abi(broken) is None
        with pytest.raises(ValueError, match="INSPECTED_ABI_DRIFT"):
            validate_policies(policies, sections, inventory=broken)
    broken = deepcopy(sections)
    broken["state_model"]["specification"]["variables"][0]["owner"] = "player"
    with pytest.raises(ValueError, match="VARIABLE_DRIFT"):
        validate_policies(policies, broken)
    broken = deepcopy(sections)
    broken["persistence"]["specification"]["stored_state"][0]["state"] = "Per-player active_phase"
    with pytest.raises(ValueError, match="PERSISTENCE_AUTHORITY_DRIFT"):
        validate_policies(policies, broken)


def test_legacy_alias_only_migrates_same_identity_and_disallows_second_writer():
    sections, _, policies = fixture()
    binding = {"state_name": "active_phase", "clock_owner_policy": policies["active_phase"]}
    variables = sections["state_model"]["specification"]["variables"]
    assert alias_is_valid("player.active_phase", binding, variables)
    assert not alias_is_valid("player.other_phase", binding, variables)
    sections["state_model"]["specification"]["updates"] = [{
        "trigger": "another action", "mutation": [{"target": "active_phase", "operator": "=",
            "value": {"kind": "literal", "value": "beta"}}]}]
    with pytest.raises(ValueError, match="MULTIPLE_WRITERS"):
        validate_policies(policies, sections)
