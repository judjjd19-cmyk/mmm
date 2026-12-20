"""General physical state owner graph; no gameplay-specific production routing."""
import json
from copy import deepcopy
from dataclasses import replace

import pytest

from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.block_instance_sampling_plan import bind_sampling_plan
from minecraft_mod_ai.placed_instance_plan import (
    bind_placed_instance_state, feature_placed_bindings, placed_fields,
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


def test_shared_input_and_late_instance_fields_use_one_access_decision():
    plan, requirement, fields, blocks = fixture("relay")
    scope = plan.request_scope
    rows = scope["behavior_requirements"]
    rows[1].update(state_reads=["phase"], state_writes=[],
                   effects="Increment the counter without player interaction.")
    rows.append(dict(rows[1], behavior_id="viewer", requirement_id="other",
                     trigger="Player right-clicks a block"))
    variables = plan.structured_sections["state_model"]["specification"]["variables"]
    variables.append(dict(variables[0], name="phase"))
    scope["approved_state_access_contract"] = {"variables": [variables[-1]]}

    class Access(Choose):
        def generate_structured_data(self, *args, data_name, parameters):
            answer = super().generate_structured_data(*args, data_name=data_name, parameters=parameters)
            if "writes" in parameters.get("properties", {}):
                assert set(parameters["properties"]["writes"]["properties"]) == set(fields)
                answer["writes"] = dict(answer["reads"])
            return answer

    router = Access("relay", "callback_block", fields, blocks)
    bound = bind_placed_instance_state(router, bind_sampling_plan(router, plan, "26.2"))
    assert placed_fields(bound) == fields
    tick = bound.request_scope["behavior_requirements"][1]
    assert tick["state_reads"] == ["phase", fields[0]]
    assert tick["state_writes"] == [fields[0]]
    assert bind_placed_instance_state(router, bound) is bound
    assert router.calls.count("select_placed_sampled_reads_relay_advance") == 1


class ActorChoice(Choose):
    def __init__(self, fields, blocks, choice):
        super().__init__("relay", "above_callback_block", fields, blocks)
        self.choice = choice

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        if data_name == "resolve_placed_actor_relay_advance":
            from minecraft_mod_ai.model_output_atomicity_contract import assert_atomic_model_schema
            assert_atomic_model_schema(parameters, surface=data_name)
            self.calls.append(data_name)
            assert json.loads(messages[-1]["content"])["creators"][0]["behavior_id"] == "relay_create"
            return {"identity": self.choice}
        return super().generate_structured_data(role, messages, data_name=data_name, parameters=parameters)


def _actor_plan(choice="placement_actor", shared=True, write=False):
    plan, requirement, fields, blocks = fixture("relay")
    variables = plan.structured_sections["state_model"]["specification"]["variables"]
    variables.append(dict(variables[0], owner="player", name="phase"))
    rows = plan.request_scope["behavior_requirements"]
    if shared:
        rows[0]["state_reads"].append("phase")
    rows[1]["state_reads"].append("phase")
    if write:
        rows[1]["state_writes"].append("phase")
    router = ActorChoice(fields, blocks, choice)
    return router, bind_sampling_plan(router, plan, "26.2"), requirement


def test_tick_can_only_read_the_confirmed_physical_creators_state():
    from minecraft_mod_ai.block_instance_sampling_plan import validate_sampling_state_owners
    from minecraft_mod_ai.placed_instance_plan import KEY
    router, plan, requirement = _actor_plan()
    with pytest.raises(ValueError, match="SAMPLING_STATE_OWNER_UNSATISFIED"):
        validate_sampling_state_owners(plan)
    bound = bind_placed_instance_state(router, plan)
    validate_sampling_state_owners(bound)
    links = feature_placed_bindings(bound, [requirement])
    assert links["relay_create"]["capture_placement_actor"] is True
    assert "capture_placement_actor" not in links["relay_remove"]
    assert links["relay_advance"]["placement_actor"]["reads"] == ["phase"]
    assert bind_placed_instance_state(None, bound) is bound
    for invalid in (None, {}, dict(links["relay_advance"]["placement_actor"], reads=["other"])):
        scope = deepcopy(bound.request_scope)
        scope[KEY][requirement]["behaviors"]["relay_advance"]["placement_actor"] = invalid
        with pytest.raises(ValueError, match="PLACED_ACTOR_EVIDENCE_DRIFT"):
            validate_sampling_state_owners(replace(bound, request_scope=scope))
    sections = deepcopy(bound.structured_sections)
    sections["state_model"]["specification"]["variables"][-1]["default"] = "5"
    with pytest.raises(ValueError, match="PLACED_ACTOR_EVIDENCE_DRIFT"):
        validate_sampling_state_owners(replace(bound, structured_sections=sections))


@pytest.mark.parametrize("choice,shared,write", [
    ("unresolved", True, False), ("placement_actor", False, False), ("placement_actor", True, True)])
def test_ambiguous_actor_or_player_mutation_cannot_borrow_a_player(choice, shared, write):
    from minecraft_mod_ai.block_instance_sampling_plan import validate_sampling_state_owners
    router, plan, requirement = _actor_plan(choice, shared, write)
    bound = bind_placed_instance_state(router, plan)
    assert ("resolve_placed_actor_relay_advance" in router.calls) == (shared and not write)
    assert "placement_actor" not in feature_placed_bindings(bound, [requirement])["relay_advance"]
    with pytest.raises(ValueError, match="SAMPLING_STATE_OWNER_UNSATISFIED"):
        validate_sampling_state_owners(bound)
