"""Exercise group ownership without model-authored Java."""
from dataclasses import replace
import json
import pytest

from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.complete_spec import ProductionModule
from minecraft_mod_ai.implementation_fact import ImplementationFact, FactType
from minecraft_mod_ai.block_instance_sampling_plan import (
    bind_sampling_plan, checked_sampling_plan, extend_sampling_artifacts, BINDING, KEY,
)
from minecraft_mod_ai.block_instance_sampling_runtime import materialized_sampling_events
from minecraft_mod_ai.block_instance_tick_abi import is_block_instance_tick, _instance_method
from minecraft_mod_ai.block_entity_owner_binding import resolve_block_entity_host_sets


class Choose:
    def __init__(self, blocks):
        self.blocks = blocks
        self.calls = 0

    def generate_structured_data(self, role, messages, *, data_name, parameters):
        from minecraft_mod_ai.model_output_atomicity_contract import assert_atomic_model_schema
        assert_atomic_model_schema(parameters, surface=data_name)
        self.calls += 1
        ports = parameters["properties"]["blocks"]["properties"]
        # Preserve intentionally invalid selections so the real schema
        # rejects unknown block identities instead of the test double hiding them.
        return {"blocks": {**{key: False for key in ports},
                           **{key: True for key in self.blocks}}}


def fixture():
    blocks = ["node_a", "node_b", "node_c", "node_d"]
    modules = tuple(ProductionModule(b, "block", {}) for b in blocks)
    facts = tuple(ImplementationFact(b + ".exists", FactType.BLOCK_EXISTS, b, parent_requirement="req")
                  for b in blocks)
    row = {"behavior_id": "advance", "requirement_id": "req", "source_quote": "Maintain installed devices.",
           "intent": "Advance each installed device", "trigger": "Server evaluates every installed device each day",
           "effects": "Update every installed device independently", "state_reads": ["phase"], "state_writes": ["phase"]}
    plan = AuthoredPlan("original", "design", structured_sections={"state_model": {"specification": {
        "variables": [{"name": "phase", "owner": "block"}]}}},
        content_design={"modules": [{"module_id": b, "kind": "block"} for b in blocks],
                        "_implementation_facts": [fact.to_dict() for fact in facts],
                        "_content_entities": [{"entity_id": b, "kind": "block",
                                               "requirement_refs": ["req"]} for b in blocks]},
        request_scope={"behavior_requirements": [row]})
    return plan, row, modules, facts, blocks


def test_exact_group_owner():
    plan, row, modules, facts, blocks = fixture()
    router = Choose(list(reversed(blocks)))
    plan = bind_sampling_plan(router, plan, "26.2")
    assert bind_sampling_plan(router, plan, "26.2") is plan and router.calls == 1
    receipts = checked_sampling_plan(plan)
    assert receipts["advance"]["blocks"] == blocks
    modules, facts = extend_sampling_artifacts(plan, modules, facts, host_sets={},
        make_module=ProductionModule, make_fact=ImplementationFact, fact_type=FactType)
    hosts = resolve_block_entity_host_sets(facts)
    assert len(hosts) == 1 and tuple(blocks) == next(iter(hosts.values()))
    assert len(modules) == 5
    owner = {"owner": "example.Registry", "path": "src/main/java/example/Registry.java",
             "sha256": "a"*64, "block_ids": ["test:" + b for b in blocks]}
    bindings = {"mod_id": "test", BINDING: json.dumps(receipts)}
    event = materialized_sampling_events(bindings, [row], {"example.Registry": owner})["advance"]
    assert event["event_field"] == "INSTANCE_TICK_ALL" and is_block_instance_tick(event)
    assert event["block_ids"] == owner["block_ids"]
    body = _instance_method(4, False)
    assert body.count("INSTANCE_TICK_ALL.invoker().tick(") == 4
    for index in range(4):
        assert f"if (actual.getBlock() == BLOCK_{index})" in body
        assert body.count(f"INSTANCE_TICK_{index}.invoker().tick(") == 1
    for ids in (owner["block_ids"][:-1], owner["block_ids"] + ["test:extra"]):
        with pytest.raises(ValueError, match="MATERIALIZED_OWNER_REQUIRED"):
            materialized_sampling_events(bindings, [row], {"other": {**owner, "block_ids": ids}})
    with pytest.raises(ValueError, match="SAMPLING_HOST_SET_DRIFT"):
        resolve_block_entity_host_sets(tuple(f for f in facts if f.object != blocks[-1]))


def test_native_and_conflicting_owners_are_not_substituted():
    plan, row, modules, facts, blocks = fixture()
    for changed in ({**row, "event_binding": "actual#EVENT"},
                    {**row, "source_site_ref": "actual#method"},
                    {**row, "trigger": "Player right-clicks a placed device block"}):
        router = Choose(blocks)
        result = bind_sampling_plan(router, replace(plan, request_scope={"behavior_requirements": [changed]}), "26.2")
        assert router.calls == 0 and KEY not in result.request_scope
    with pytest.raises(Exception):
        bind_sampling_plan(Choose(["not_registered"]), plan, "26.2")
    selected = bind_sampling_plan(Choose(blocks), plan, "26.2")
    with pytest.raises(ValueError, match="GROUP_CONFLICT"):
        extend_sampling_artifacts(selected, modules, facts, host_sets={"existing": (blocks[0],)},
            make_module=ProductionModule, make_fact=ImplementationFact, fact_type=FactType)
