"""A material owner cannot disappear at a later representation boundary."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from minecraft_mod_ai import conversion_material_admission, fixed_template_generation
from minecraft_mod_ai.content_design_graph import _materialize_authored_resource_definitions
from minecraft_mod_ai.source_recipe_collection import materialize_recipe_collection
from minecraft_mod_ai.runtime_material_contract import (
    RESOURCE_ROLES, stamp_authored_material_graph, needs_material_reauthoring,
)


def test_data_owner_first_and_material_owner_has_nonempty_schema(monkeypatch):
    from jsonschema import Draft202012Validator
    record = {"kind": "registry", "purpose": "An input-to-output mapping",
              "source_requirement_id": "r", "owner": "system"}
    entity = {"entity_id": "raw", "kind": "item", "role": "Input",
              "source_clauses": [], "requirement_refs": ["r"], "implementation_obligations": []}
    result = {**entity, "entity_id": "finished", "role": "Output"}
    entities = {"raw": entity, "finished": result}
    role = "read_only_data"
    calls = []
    def decide(*args, **kw):
        fields = kw["response_schema"]["properties"]
        calls.append(list(fields))
        if "resource_role" in fields:
            return {"resource_role": role}
        if "kind" in fields:
            assert "none" not in fields["kind"]["enum"]
            return {"kind": "runtime_conversion"}
        if "recipes" in fields:
            assert fields["recipes"]["minItems"] == 1
            return {"recipes": [{"kind": "crafting_recipe", "execution_owner": "runtime_action",
                                 "ingredients": ["raw"], "result": "finished", "runtime_details": ""}]}
        if "0" in fields:
            return {"0": {"inputs": ["consumed_item"], "output": "produced_item"}}
        raise AssertionError(fields)
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", decide)
    router = SimpleNamespace(generate_text=lambda *a, **kw: None)
    roles, transfers = {}, {}
    def compile_rows():
        return _materialize_authored_resource_definitions(
            entities, {"data_resources": [record]},
            [{"requirement_id": "r", "requirement": "Process a carried item."}],
            router=router, resource_roles=roles, runtime_conversions=transfers)
    assert compile_rows() == ()
    assert calls == [["resource_role"]]
    assert not transfers and roles["0"]["resource_role"] == "read_only_data"
    role = "material_transfer"
    assert compile_rows() == ()
    assert roles["0"]["resource_role"] == "material_transfer"
    assert transfers["0"][0]["ingredients"] == ["raw"]
    assert transfers["0"][0]["result"] == "finished"
    assert calls.count(["resource_role"]) == 2
    design = {"_request_requirements": [{"requirement_id": "r"}],
              "_content_entities": list(entities.values()), RESOURCE_ROLES: roles,
              "_runtime_item_conversions": transfers}
    stamp_authored_material_graph(design)
    assert not needs_material_reauthoring(design, [record])
    damaged = deepcopy(design)
    damaged["_runtime_item_conversions"] = {}
    assert needs_material_reauthoring(damaged, [record])
    legacy = {"_request_requirements": [{"requirement_id": "r"}], "_content_entities": []}
    assert needs_material_reauthoring(legacy, [record])


def test_admitted_material_owner_cannot_return_empty_collection(monkeypatch):
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value",
                        lambda *a, **kw: {"recipes": []})
    with pytest.raises(ValueError, match="CARDINALITY_INVALID"):
        materialize_recipe_collection(
            {"kind": "registry", "source_requirement_id": "r"},
            "Process the material", {}, source_record_index=0,
            router=SimpleNamespace(generate_text=lambda *a, **kw: None),
            require_resource_authority=True, resource_role="material_transfer",
            runtime_conversions={})
