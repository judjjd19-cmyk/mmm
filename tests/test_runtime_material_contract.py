"""An old prepared/compiled projection must never bypass material admission."""
from copy import deepcopy
import pytest
from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.runtime_material_contract import (
    KEY, stamp_authored_material_graph, needs_material_reauthoring,
    invalidate_stale_material_projection, assert_material_graph_current,
)


def material_design():
    return {"_runtime_item_conversions": {"0": [
        {"recipe_id": "a", "ingredients": ["ore", "ore"], "result": "alloy",
         "runtime_details": "heated", "source_requirement_id": "r",
         "source_record_sha256": "source"}]},
        "_content_entities": [{"entity_id": "ore", "kind": "item", "role": "raw material",
                               "requirement_refs": ["r"]},
                              {"entity_id": "alloy", "kind": "item", "role": "output",
                               "requirement_refs": ["r"]}],
        "modules": [{"module_id": "alloy", "kind": "item"}]}


def test_legacy_typed_projection_is_regenerated_from_same_reviewed_source():
    plan = AuthoredPlan("process material", "reviewed source",
                        structured_sections={"resources_and_ui": {"specification": {"data_resources": []}}},
                        request_scope={"requirements": [{"requirement_id": "r"}],
                                       "source_ui_behavior_plan": {"old": 1}},
                        content_design=material_design(), typed_plan_ir={"schema": "old"})
    assert needs_material_reauthoring(plan.content_design)
    with pytest.raises(ValueError, match="RUNTIME_MATERIAL_REAUTHOR_REQUIRED"):
        assert_material_graph_current(plan.content_design)
    repaired = invalidate_stale_material_projection(plan)
    assert repaired.structured_sections == plan.structured_sections
    assert repaired.request_scope["requirements"] == plan.request_scope["requirements"]
    assert repaired.typed_plan_ir == {}
    assert repaired.content_design == {}
    assert "source_ui_behavior_plan" not in repaired.request_scope
    assert plan.typed_plan_ir == {"schema": "old"}


def test_current_graph_and_unchanged_ports_can_reuse():
    design = material_design()
    stamp_authored_material_graph(design)
    assert_material_graph_current(design)
    design["unrelated"] = {"data": 10}
    assert not needs_material_reauthoring(design)
    changed = deepcopy(design)
    changed["_runtime_item_conversions"]["0"][0]["ingredients"] = ["ore"]
    assert needs_material_reauthoring(changed)
    changed = deepcopy(design)
    changed["_content_entities"][0]["role"] = "other"
    assert needs_material_reauthoring(changed)
    changed = deepcopy(design)
    changed[KEY]["policy_sha256"] = "obsolete"
    assert needs_material_reauthoring(changed)


def test_no_conversion_keeps_unrelated_legacy_plan():
    plan = AuthoredPlan("read data", "review", content_design={"modules": []},
                        typed_plan_ir={"schema": "old"})
    assert invalidate_stale_material_projection(plan) is plan


def test_unregistered_port_cannot_get_current_stamp():
    design = material_design()
    design["_runtime_item_conversions"]["0"][0]["result"] = "unknown"
    with pytest.raises(ValueError, match="RUNTIME_MATERIAL_PORT_NOT_REGISTERED"):
        stamp_authored_material_graph(design)


def test_legacy_native_recipe_projection_cannot_bypass_material_admission():
    design = material_design()
    design["_runtime_item_conversions"] = {}
    design["_content_entities"].append({
        "entity_id": "native", "kind": "crafting_recipe",
        "host_derived_resource_definition": True,
        "recipe_collection_ingredients": ["ore", "ore"],
        "recipe_collection_result": "alloy"})
    assert needs_material_reauthoring(design)
    stamp_authored_material_graph(design)
    assert not needs_material_reauthoring(design)
    design["_content_entities"][-1]["recipe_collection_ingredients"] = ["ore"]
    assert needs_material_reauthoring(design)
