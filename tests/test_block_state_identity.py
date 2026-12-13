"""Exact block scalar identity with original lifecycle and writer evidence."""
from copy import deepcopy
from dataclasses import replace

import pytest

from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.block_state_identity import (
    candidate_groups, reconcile_block_state_identity, validate_block_state_identity,
    restore_block_state_alias_bindings, KEY,
)


def fixture():
    fields = [
        {"name": "phase_index", "owner": "block", "type": "int", "unit": "unitless",
         "default": "0", "domain": "Index of the installed device phase, starts at zero."},
        {"name": "device_progress", "owner": "block", "type": "int", "unit": "unitless",
         "default": "0", "domain": "Same installed device phase, increments daily up to its maximum."},
        {"name": "phase_value", "owner": "block", "type": "int", "unit": "unitless",
         "default": "0", "domain": "Same device phase index, retained if disabled."},
        {"name": "power", "owner": "block", "type": "int", "unit": "unitless",
         "default": "0", "domain": "Independent power counter."},
    ]
    def behavior(identity, trigger, effect, writes, reads=(), observed=()):
        return {"behavior_id": identity, "requirement_id": "r", "source_quote": "Maintain the device.",
                "intent": identity, "trigger": trigger, "effects": effect, "source_status": "grounded",
                "state_reads": list(reads), "state_writes": list(writes), "runtime_state_reads": list(observed)}
    rows = [
        behavior("place", "Player right-clicks a block", "Reset device phase to zero.", ["phase_index"]),
        behavior("advance", "Server observes placed devices",
                 "On each in-game day cycle increment the device phase if enabled.", ["device_progress"]),
        behavior("recheck", "The device policy changes at a boundary",
                 "If enabled, continue through the normal phase increment. Add no repeat beyond the daily tick.",
                 ["phase_value"], observed=["resources_and_ui.data_resources[0]"]),
        behavior("power", "Player right-clicks the power control block", "Set independent power.", ["power"]),
    ]
    bindings = {"block." + v["name"]: {"binding": "new_scalar_state", "original_name": "block." + v["name"],
                 "state_name": v["name"], "variable": deepcopy(v)} for v in fields}
    return AuthoredPlan("Maintain the device.", "design", structured_sections={
        "state_model": {"specification": {"variables": fields}},
        "persistence": {"specification": {"stored_state": [{
            "state": "Stored device fields: phase_index (int), power (int).",
            "source_requirement_id": "r"}]}}},
        request_scope={"requirements": [{"requirement_id": "r", "statement": "Maintain the device."}],
                       "behavior_requirements": rows, "behavior_state_bindings": bindings})


class Choose:
    def __init__(self):
        self.calls = 0

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        from minecraft_mod_ai.model_output_atomicity_contract import assert_atomic_model_schema
        assert_atomic_model_schema(parameters, surface=data_name)
        self.calls += 1
        if data_name.startswith("resolve_block_scalar_identity_"):
            return {"canonical": "phase_index", "aliases": {
                key: key in {"device_progress", "phase_value"}
                for key in parameters["properties"]["aliases"]["properties"]}}
        if data_name.startswith("resolve_redundant_block_writer_"):
            return {"choice": 0}
        raise AssertionError(data_name)


def test_single_state_single_recurring_writer():
    plan = fixture()
    router = Choose()
    assert candidate_groups(plan)[0]["stored_names"] == ["phase_index", "power"]
    result = reconcile_block_state_identity(router, plan)
    assert router.calls == 2
    assert [v["name"] for v in result.structured_sections["state_model"]["specification"]["variables"]] == ["phase_index", "power"]
    by_id = {r["behavior_id"]: r for r in result.request_scope["behavior_requirements"]}
    assert set(by_id) == {"place", "advance", "power"}
    assert by_id["place"]["state_writes"] == ["phase_index"]
    assert by_id["advance"]["state_reads"] == by_id["advance"]["state_writes"] == ["phase_index"]
    assert by_id["advance"]["runtime_state_reads"] == ["resources_and_ui.data_resources[0]"]
    assert result.request_scope["behavior_state_bindings"]["block.phase_value"]["state_name"] == "phase_index"
    validate_block_state_identity(result)
    assert reconcile_block_state_identity(router, result) is result and router.calls == 2
    assert "phase_value" in [v["name"] for v in plan.structured_sections["state_model"]["specification"]["variables"]]
    missing = deepcopy(result.request_scope)
    del missing["behavior_state_bindings"]["block.phase_value"]
    with pytest.raises(ValueError, match="BINDING_DRIFT"):
        validate_block_state_identity(replace(result, request_scope=missing))
    validate_block_state_identity(restore_block_state_alias_bindings(replace(result, request_scope=missing)))
    broken = deepcopy(result.request_scope)
    broken["behavior_requirements"].append(plan.request_scope["behavior_requirements"][2])
    with pytest.raises(ValueError, match="DELEGATED_WRITER_REAPPEARED"):
        validate_block_state_identity(replace(result, request_scope=broken))


def test_independent_persisted_field_cannot_be_an_alias():
    plan = fixture()
    class Bad(Choose):
        def generate_structured_data(self, *args, **kwargs):
            return {"canonical": "phase_index", "aliases": {"power": True}}
    with pytest.raises(Exception):
        reconcile_block_state_identity(Bad(), plan)
    assert not candidate_groups(replace(plan, content_design={"refs": ["state_model.variables[0]"]}))
    assert not candidate_groups(replace(plan, existing_input_sha256="x"))
