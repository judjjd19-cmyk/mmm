from copy import deepcopy
from types import SimpleNamespace

import pytest

from minecraft_mod_ai import clock_owned_state as clock


def fixture():
    variable = {"name": "world_phase", "owner": "server", "type": "string",
                "default": "low", "domain": "low | high", "unit": "unitless"}
    sections = {
        "state_model": {"specification": {"variables": [variable]}},
        "integration": {"specification": {"responsibilities": [
            {"source_requirement_id": "r", "caller": "consumer",
             "callee": "world clock", "contract":
                 "world_phase repeats low for two game days and high for three game days"}]}}}
    return variable, sections


def test_missing_server_clock_producer_receipt_and_runtime_lowering():
    variable, sections = fixture()
    evidence = clock._missing_producer_evidence(sections, variable)
    assert evidence["kind"] == "missing_server_state_producer"
    policy = {
        "schema": clock.SCHEMA, "original_variable": variable,
        "values": ["low", "high"], "phase_days": [2, 3],
        "clock_abi": {"event_id": clock.EVENT_ID, "source_symbol_refs": ["a", "b", "c"],
                      "clock": "server.overworld().getGameTime()",
                      "day_ticks": clock.CONSTANTS + ".TICKS_PER_GAME_DAY"},
        "evidence": evidence, "evidence_sha256": clock._digest(evidence),
        "producer_witness_ref": "integration.responsibilities[0]",
        "retired_mutations": [], "runtime_verified": False,
    }
    members, register = clock.render_clock_lifecycle({"world_phase": policy}, sections)
    assert "AuthoredStateModel.writeState_world_phase" in members
    assert "START_SERVER_TICK" in register
    assert "floorMod(day, 5L)" in members
    assert not clock._approved_clock_writer({}, evidence)
    wrong = deepcopy(policy)
    wrong["producer_witness_ref"] = "integration.responsibilities[9]"
    with pytest.raises(ValueError, match="CLOCK_STATE_PERSISTENCE_AUTHORITY_DRIFT"):
        clock.validate_policies({"world_phase": wrong}, sections)
    changed = deepcopy(sections)
    changed["integration"]["specification"]["responsibilities"][0]["contract"] = "manual world_phase"
    with pytest.raises(ValueError, match="CLOCK_STATE_PERSISTENCE_AUTHORITY_DRIFT"):
        clock.validate_policies({"world_phase": policy}, changed)


def test_missing_producer_does_not_claim_per_player_or_existing_writer():
    variable, sections = fixture()
    assert clock._missing_producer_evidence(sections, {**variable, "owner": "player"}) is None
    sections["state_model"]["specification"]["updates"] = [
        {"trigger": "manual", "mutation": [{"target": "world_phase", "operator": "=",
         "value": {"kind": "literal", "value": "high"}}]}]
    assert clock._missing_producer_evidence(sections, variable) is None
