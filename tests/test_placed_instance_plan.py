"""General physical state owner graph; no gameplay-specific production routing."""
import json
from copy import deepcopy
from dataclasses import replace

import pytest
from jsonschema.exceptions import ValidationError

from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.block_instance_sampling_plan import bind_sampling_plan
from minecraft_mod_ai.placed_instance_plan import (
    bind_placed_instance_state, feature_placed_bindings, placed_fields, KEY,
)


class Choose:
    def __init__(self, prefix, position, fields, blocks):
        self.prefix, self.position, self.fields, self.blocks = prefix, position, fields, blocks
        self.calls = []

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        from minecraft_mod_ai.model_output_atomicity_contract import assert_atomic_model_schema
        assert_atomic_model_schema(parameters, surface=data_name)
        self.calls.append(data_name)
        if data_name.startswith("select_block_instance_sampling_group_"):
            return {"blocks": {key: key in self.blocks
                               for key in parameters["properties"]["blocks"]["properties"]}}
        if data_name.startswith("select_placed_sampled_reads_"):
            return {"reads": {key: key == self.fields[0]
                              for key in parameters["properties"]["reads"]["properties"]}}
        row = json.loads(messages[-1]["content"])["behavior"]
        branches = {b["properties"]["mode"]["enum"][0]: b["properties"]
                    for b in parameters["anyOf"]}
        if row["behavior_id"] == self.prefix + "_create":
            ports = branches["create"]["reads"]["properties"]
            return {"mode": "create", "position": self.position, "reads": {key: False for key in ports}}
        if row["behavior_id"] == self.prefix + "_remove":
            ports = branches["remove"]["reads"]["properties"]
            return {"mode": "remove", "reads": {key: key == self.fields[0] for key in ports}}
        raise AssertionError(data_name)


def fixture(prefix):
    requirement = "requirement_" + prefix
    blocks = [prefix + "_a", prefix + "_b"]
    fields = [prefix + "_counter", prefix + "_enabled"]
    def behavior(suffix, trigger, writes=(), reads=()):
        return {"behavior_id": prefix + "_" + suffix, "requirement_id": requirement,
                "source_quote": "Maintain the installed instance.", "intent": suffix,
                "trigger": trigger, "effects": suffix + " the actual instance.",
                "state_reads": list(reads), "state_writes": list(writes),
                "source_status": "grounded"}
    rows = [
        behavior("create", "Player right-clicks a block", fields),
        behavior("advance", "Server evaluates every installed instance", [fields[0]], [fields[1]]),
        behavior("remove", "Player right-clicks a block", reads=[fields[0]]),
        behavior("help", "Player clicks a screen button"),
    ]
    variables = [{"name": field, "owner": "block", "type": kind, "unit": "unitless",
                  "default": default, "domain": "Declared per-instance value."}
                 for field, kind, default in zip(fields, ("int", "boolean"), ("0", "false"))]
    plan = AuthoredPlan("Maintain the installed instance.", "design", structured_sections={
        "state_model": {"specification": {"variables": variables,
          "transitions": [{"from_state": "idle", "to_state": fields[1], "mutation": []}]}}},
        content_design={"modules": [{"module_id": b, "kind": "block"} for b in blocks],
          "_implementation_facts": [{"fact_type": "BLOCK_EXISTS", "subject": b} for b in blocks],
          "_content_entities": [{"entity_id": b, "kind": "block", "requirement_refs": [requirement]} for b in blocks]},
        request_scope={"behavior_requirements": rows})
    return plan, requirement, fields, blocks


@pytest.mark.parametrize("prefix,position", [
    ("energy_terminal", "callback_block"),
    ("security_sensor", "hit_face_adjacent"),
    ("ore_processor", "above_callback_block"),
])
def test_same_engine_independent_owner_graphs(prefix, position):
    plan, requirement, fields, blocks = fixture(prefix)
    router = Choose(prefix, position, fields, blocks)
    plan = bind_sampling_plan(router, plan, "26.2")
    bound = bind_placed_instance_state(router, plan)
    data = feature_placed_bindings(bound, [requirement])
    assert set(data) == {prefix + "_" + s for s in ("create", "advance", "remove")}
    assert [data[prefix + "_" + s]["mode"] for s in ("create", "advance", "remove")] == [
        "create", "update", "remove"]
    assert data[prefix + "_create"]["position"] == position
    assert placed_fields(bound) == sorted(fields)
    assert all(data[b]["fields"] == sorted(fields) for b in data)
    rows = {r["behavior_id"]: r for r in bound.request_scope["behavior_requirements"]}
    assert set(rows[prefix + "_advance"]["state_reads"]) == set(fields)
    assert rows[prefix + "_create"]["runtime_state_writes"] == ["block.state"]
    assert rows[prefix + "_remove"]["runtime_state_writes"] == ["block.state"]
    assert bind_placed_instance_state(None, bound) is bound
    missing = deepcopy(bound.request_scope)
    next(r for r in missing["behavior_requirements"] if r["behavior_id"] == prefix + "_remove")[
        "runtime_state_writes"] = []
    with pytest.raises(ValueError, match="NATIVE_TRANSITION_REQUIRED"):
        placed_fields(replace(bound, request_scope=missing))
    assert not placed_fields(bind_placed_instance_state(router,
        replace(plan, existing_input_sha256="existing-save")))
    sections = deepcopy(plan.structured_sections)
    sections["state_model"]["specification"]["updates"] = [{
        "mutation": [{"target": fields[0], "operator": "=", "value": {"kind": "literal", "value": 0}}]}]
    assert not placed_fields(bind_placed_instance_state(router, replace(plan, structured_sections=sections)))
