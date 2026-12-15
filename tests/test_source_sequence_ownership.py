"""A state-flow envelope must not become a new or duplicate callback."""
from copy import deepcopy
from dataclasses import dataclass
import json

import pytest

from minecraft_mod_ai.source_sequence_ownership import (
    KEY, bind_ordered_behavior_sequences, validate_ordered_behavior_sequences,
)


@dataclass
class Plan:
    request_scope: dict
    structured_sections: dict


def fixture():
    first = "Phase-change event is dispatched during daily phase detection"
    rows = [
        {"behavior_id": "clock", "trigger": first + " (once per phase change).",
         "effects": "Refresh the available entries.", "state_reads": [], "state_writes": []},
        {"behavior_id": "native", "trigger": "Player right-clicks a placed docking block.",
         "effects": "Validate and process the selected entry.", "state_reads": [], "state_writes": []},
        {"behavior_id": "command", "trigger": "Player issues the choose_entry command.",
         "effects": "Validate and process the selected entry.", "state_reads": [], "state_writes": []},
        {"behavior_id": "compound",
         "trigger": first + ", and a subsequent docking interaction or choose_entry command selects an entry.",
         "effects": "On phase-change dispatch, the server resets the selected entry. "
                    "When a docking interaction or the choose_entry command then resolves the entry, "
                    "it reads the selection and validates the active phase before processing.",
         "state_reads": ["selection"], "state_writes": ["selection"]},
    ]
    for row in rows:
        row.update(requirement_id="device", source_quote="Phase based processing.",
                   intent="Execute the approved operation.", source_status="grounded")
    return Plan({"behavior_requirements": rows}, {"state_model": {"specification": {
        "updates": [{"source_requirement_id": "device", "trigger": "On phase-change event dispatch",
                     "mutation": [{"target": "selection", "operator": "="}]}]}}})


class Router:
    def __init__(self, change=None):
        self.change = change

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        assert data_name == "source_sequence_owner_allocation"
        payload = json.loads(messages[-1]["content"])
        assert payload["write_stage_authority"] == ({} if self.change == "shared_write" else {"p1": 0})
        assert set(payload["candidates"][0]) == {"clock"}
        assert set(payload["candidates"][1]) == {"native", "command"}
        decision = {"decision": "bind", "stage0": [{"owner": "clock", "ports": ["p1"]}],
                    "stage1": [{"owner": "native", "ports": ["p0"]},
                               {"owner": "command", "ports": ["p0"]}]}
        if self.change == "retain":
            return {"decision": "retain", "stage0": [], "stage1": []}
        if self.change == "wrong_write":
            decision["stage0"][0]["ports"] = []
            decision["stage1"][0]["ports"].append("p1")
        if self.change == "lost_read":
            for entry in decision["stage1"]:
                entry["ports"] = []
        if self.change == "missing_alternative":
            decision["stage1"].pop()
        if self.change == "missing_path_read":
            decision["stage1"][1]["ports"] = []
        if self.change == "shared_write":
            decision["stage1"][1]["ports"].append("p1")
        return decision


def test_sequence_binds_distinct_owners_and_accesses_without_new_handler():
    plan = fixture()
    before = deepcopy(plan)
    bound = bind_ordered_behavior_sequences(Router(), plan)
    assert plan == before
    rows = {r["behavior_id"]: r for r in bound.request_scope["behavior_requirements"]}
    assert set(rows) == {"clock", "native", "command"}
    assert rows["clock"]["state_writes"] == ["selection"]
    assert rows["clock"]["state_reads"] == []
    assert "resets the selected entry" in rows["clock"]["effects"]
    assert "processing" not in rows["clock"]["effects"]
    for owner in ("native", "command"):
        assert rows[owner]["state_reads"] == ["selection"]
        assert rows[owner]["state_writes"] == []
        assert "validates the active phase" in rows[owner]["effects"]
        assert "resets the selected entry" not in rows[owner]["effects"]
    assert bound.request_scope[KEY]["compound"]["source_behavior"] == before.request_scope["behavior_requirements"][-1]
    validate_ordered_behavior_sequences(bound)
    assert bind_ordered_behavior_sequences(Router(), bound) is bound


@pytest.mark.parametrize("change,error", [
    ("wrong_write", "WRITE_AUTHORITY_MISMATCH"),
    ("lost_read", "ACCESS_COVERAGE"),
    ("missing_alternative", "ACTIVATION_COVERAGE"),
    ("missing_path_read", "ALTERNATIVE_READ_MISSING"),
    ("shared_write", "SHARED_WRITE_REQUIRES_COMMON_OWNER"),
])
def test_invalid_sequence_allocation_never_removes_source(change, error):
    plan = fixture()
    if change == "shared_write":
        # Even without a declared stage restriction, a write cannot be
        # attached to only one of two alternatives with a shared body.
        plan.structured_sections["state_model"]["specification"]["updates"] = []
    before = deepcopy(plan)
    with pytest.raises(ValueError, match=error):
        bind_ordered_behavior_sequences(Router(change), plan)
    assert plan == before


def test_declined_allocation_keeps_original_and_drift_fails_closed():
    plan = fixture()
    assert bind_ordered_behavior_sequences(Router("retain"), plan) is plan
    result = bind_ordered_behavior_sequences(Router(), plan)
    result.request_scope["behavior_requirements"] = result.request_scope["behavior_requirements"][1:]
    with pytest.raises(ValueError, match="OWNER_DRIFT"):
        validate_ordered_behavior_sequences(result)



def test_empty_access_schema_is_valid_and_compound_peer_is_not_an_owner():
    from jsonschema import Draft202012Validator
    from minecraft_mod_ai.source_sequence_ownership import _schema, _candidates, sequence_parts
    Draft202012Validator.check_schema(_schema([{"a": {}}, {"b": {}}], {}))
    plan = fixture()
    raw = plan.request_scope["behavior_requirements"][-1]
    extra = {**raw, "behavior_id": "composite_peer",
             "trigger": "Player right-clicks a placed dock block; player right-clicks a placed output block."}
    plan.request_scope["behavior_requirements"].append(extra)
    choices = _candidates(raw, sequence_parts(raw), plan.request_scope["behavior_requirements"])
    assert "composite_peer" not in choices[1]



def test_native_and_command_alternatives_bind_by_distinct_occurrence_type():
    from minecraft_mod_ai.source_sequence_ownership import _candidates, sequence_parts
    plan = fixture()
    raw = plan.request_scope["behavior_requirements"][-1]
    raw["trigger"] = raw["trigger"].replace("docking interaction", "right-click on a placed docking block")
    choices = _candidates(raw, sequence_parts(raw), plan.request_scope["behavior_requirements"])
    assert set(choices[1]) == {"native", "command"}
    bound = bind_ordered_behavior_sequences(Router(), plan)
    validate_ordered_behavior_sequences(bound)


def test_reconciled_owner_cannot_drop_a_live_declared_state_port():
    plan = fixture()
    plan.structured_sections["state_model"]["specification"]["variables"] = [
        {"name": "selection", "type": "string", "owner": "player"}]
    bound = bind_ordered_behavior_sequences(Router(), plan)
    bound.request_scope["behavior_requirements"][1]["state_reads"] = []
    with pytest.raises(ValueError, match="LIVE_STATE_PORT_LOST"):
        validate_ordered_behavior_sequences(bound)
