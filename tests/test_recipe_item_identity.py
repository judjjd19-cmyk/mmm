"""Recipe identity decisions must change actual ports, not just add a warning."""
from copy import deepcopy
from types import SimpleNamespace

from minecraft_mod_ai.recipe_item_identity import identity_candidates, apply_identity_choices
from minecraft_mod_ai.source_recipe_collection import materialize_recipe_collection


def test_same_owner_recipe_port_refinement_preserves_distinct_variants():
    row = {"source_requirement_id": "food"}
    source = {"original_requirement": "Prepare a cooked meal",
              "exact_source_record": row,
              "source_registry_definitions": []}
    existing = {"meal": {"entity_id": "meal", "kind": "item", "role": "Cooked meal",
                         "requirement_refs": ["food"], "source_clauses": ["Prepare meal"],
                         "implementation_obligations": ["Edible"]},
                "foreign": {"entity_id": "foreign", "kind": "item",
                            "requirement_refs": ["other"]},
                "station": {"entity_id": "station", "kind": "block",
                            "requirement_refs": ["food"]}}
    pending = {"bread": {"entity_id": "bread", "kind": "item",
                         "requirement_refs": ["food"], "source_clauses": ["Bake bread"],
                         "implementation_obligations": ["Freshly baked bread"]},
               "flour": {"entity_id": "flour", "kind": "item",
                         "requirement_refs": ["food"]}}
    candidates = identity_candidates(row, source, existing, pending)
    assert candidates == {"bread": ["meal"], "flour": ["meal"]}
    before = deepcopy(existing)
    aliases, updated = apply_identity_choices(candidates,
        {"bread": "reuse:meal", "flour": "distinct"}, existing, pending)
    assert aliases == {"bread": "meal"}
    assert updated["meal"]["implementation_obligations"] == ["Edible", "Freshly baked bread"]
    assert updated["meal"]["source_clauses"] == ["Prepare meal", "Bake bread"]
    assert existing == before
    assert apply_identity_choices(candidates, {"bread": "reuse:meal", "flour": "reuse:meal"},
                                  existing, pending) == ({}, {})
    source["source_registry_definitions"] = [{"result_item_id": "bread"}]
    assert "bread" not in identity_candidates(row, source, existing, pending)


def test_recipe_producer_rewrites_ports_before_publication(monkeypatch):
    from minecraft_mod_ai import fixed_template_generation
    rows = {"meal": {"entity_id": "meal", "kind": "item", "role": "Cooked meal",
                     "requirement_refs": ["food"], "source_clauses": ["Prepare meal"],
                     "implementation_obligations": ["Edible"]}}
    record = {"kind": "registry", "purpose": "Meal recipes", "source_requirement_id": "food"}
    registry = [{"identifier": "recipe_catalog", "purpose": "One baked meal using two wheat."}]
    calls = []
    def author(router, role, messages, **kwargs):
        import json
        schema = kwargs["response_schema"]["properties"]
        calls.append(frozenset(schema))
        if "resource_role" in schema:
            # Host-owned material admission precedes registry port mapping.
            return {"resource_role": "material_transfer"}
        if "0" in schema:
            # Canonical port roles for the authored recipe's two ingredients.
            return {"0": {"inputs": ["consumed_item", "consumed_item"],
                          "output": "produced_item"}}
        context = json.loads(messages[-1]["content"])
        if "recipes" in schema:
            assert context["source_registry_definitions"] == registry
            return {"recipes": [{"execution_owner": "runtime_action", "kind": "crafting_recipe",
                "ingredients": ["minecraft:wheat", "minecraft:wheat"],
                "result": {"new_item_id": "bread", "role": "Baked wheat meal"},
                "runtime_details": "Player action"}]}
        return {"bread": "reuse:meal"}
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", author)
    transfers, progress = {}, {}
    def run(entities, output):
        return materialize_recipe_collection(record, "Prepare a meal", entities,
            source_record_index=0, router=SimpleNamespace(generate_text=lambda: None),
            runtime_conversions=output, runtime_only=True,
            registry_records=registry, progress=progress)
    original = deepcopy(rows)
    assert run(rows, transfers) == []
    assert set(rows) == {"meal"}
    assert transfers["0"][0]["result"] == "meal"
    assert transfers["0"][0]["ingredients"] == ["minecraft:wheat", "minecraft:wheat"]
    assert "Baked wheat meal" in rows["meal"]["implementation_obligations"]
    # Initial roles and the changed final ports are separate admission gates.
    assert len(calls) == 5
    assert sum("resource_role" in fields for fields in calls) == 1
    assert sum("0" in fields for fields in calls) == 2
    assert sum("recipes" in fields for fields in calls) == 1
    assert sum("bread" in fields for fields in calls) == 1
    first_calls = tuple(calls)
    replay = {}
    assert run(original, replay) == []
    assert replay == transfers
    assert tuple(calls) == first_calls
