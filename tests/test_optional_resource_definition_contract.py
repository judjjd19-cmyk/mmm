from __future__ import annotations

from minecraft_mod_ai.authored_content_contract import (
    CONTENT_CONCERN_MINIMUM_ENTITY_COUNT,
)
from minecraft_mod_ai.complete_spec import ProductionModule
from minecraft_mod_ai.content_design_contract import (
    CONTENT_CONCERN_KINDS,
    PRIMARY_CONTENT_KINDS,
    RESOURCE_DEFINITION_KINDS,
    resource_definition_kind_for_data_resource,
)
from minecraft_mod_ai.content_design_graph import (
    _materialize_authored_resource_definitions,
    _native_resource_module_config,
)
from minecraft_mod_ai.extended_content_generator import (
    validate_extended_module_contract,
)
from minecraft_mod_ai.implementation_fact import FactType


def test_materialized_data_resource_reaches_typed_coverage_and_artifact_jobs(monkeypatch):
    from minecraft_mod_ai import content_design_graph
    from minecraft_mod_ai.authored_content_contract import (
        content_owned_refs,
        content_request_catalog,
    )
    from minecraft_mod_ai.authored_plan import AuthoredPlan
    from minecraft_mod_ai.authored_production import _compile_content_artifact_graph
    from minecraft_mod_ai.complete_planner import _serialize_content_design
    from minecraft_mod_ai.host_version_catalog import host_target
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS

    prompt = "Group the new climbing gloves under a gear tag."
    specification = {key: [] for key in DETAIL_RECORDS["resources_and_ui"]}
    specification["inapplicable_concerns"] = []
    specification["data_resources"] = [{
        "kind": "item tag", "purpose": "climbing gear", "owner": "climbing_gloves",
        "source_requirement_id": "climbing_gear",
    }]
    sections = {"resources_and_ui": {"specification": specification, "constraint_evidence_refs": []}}
    scope = {"requirements": [{"requirement_id": "climbing_gear", "statement": prompt}]}

    def records(_router, identifier, *, context, **_kwargs):
        if identifier == "design/content_entity":
            rows = [{"entity_id": "climbing_gloves", "kind": "item", "role": "Climbing gloves"}]
        elif identifier == "design/content_relation":
            tag = next(node for node in context["entities"] if node["kind"] == "registry_tag")
            rows = [{"relation_type": "contains", "source_id": tag["entity_id"],
                     "target_id": "climbing_gloves"}]
        elif identifier == "design/content_property" and context["entity"]["kind"] == "item":
            rows = [{"property": key, "value": value} for key, value in (
                ("display_name", "Climbing Gloves"), ("main_color", "#456ABC"),
                ("shape", "gloves"),
            )]
        else:
            rows = []
        return {"records": rows}

    monkeypatch.setattr(content_design_graph, "run_record_template", records)
    design = _serialize_content_design(content_design_graph.compile_content_graph(
        prompt, object(), request_catalog=content_request_catalog(sections, request_scope=scope),
        mod_id="gear",
    ))
    assert content_owned_refs(sections, design) == {"resources_and_ui.data_resources"}
    resource_fact = next(fact for fact in design["_implementation_facts"]
                         if fact["fact_type"] == "REGISTRY_TAG")
    resource_fact["parent_requirement"] = "unrelated_owner"
    assert content_owned_refs(sections, design) == set()
    resource_fact["parent_requirement"] = "climbing_gear"

    adapter = host_target("26.2")
    assert not adapter.deterministic_module_kinds
    modules, _, jobs = _compile_content_artifact_graph(
        AuthoredPlan(prompt, "Saved design", structured_sections=sections, content_design=design),
        adapter=adapter, mod_id="gear", package_name="test.gear",
    )
    tag = next(module for module in modules if module.kind == "tag")
    assert tag.config["values"] == ["gear:climbing_gloves"]
    assert any(job.owner_module == tag.module_id and job.canonical_leaf == "minecraft/tag/entries"
               for job in jobs)


def _owned(requirement_id: str) -> dict[str, object]:
    return {
        "requirement_id": requirement_id,
        "requirement": f"Implement {requirement_id}",
    }


def _primary(kind: str, entity_id: str) -> dict[str, object]:
    return {
        "entity_id": entity_id,
        "kind": kind,
        "role": entity_id,
        "requirement_refs": ["gameplay"],
        "source_clauses": ["gameplay"],
        "implementation_obligations": [entity_id],
    }


def test_all_source_concerns_keep_coverage_separate_from_new_entity_count() -> None:
    # A gameplay interaction may be a method on an existing owner or a typed
    # event handler. An asset may be data attached to an existing item/screen.
    # A display may use an existing GUI. None requires inventing a NEW entity.
    assert set(CONTENT_CONCERN_MINIMUM_ENTITY_COUNT) == set(CONTENT_CONCERN_KINDS)
    assert all(value == 0 for value in CONTENT_CONCERN_MINIMUM_ENTITY_COUNT.values())


def test_primary_discovery_vocabulary_excludes_resource_definitions() -> None:
    assert set(PRIMARY_CONTENT_KINDS).isdisjoint(RESOURCE_DEFINITION_KINDS)
    for kinds in CONTENT_CONCERN_KINDS.values():
        assert set(kinds).isdisjoint(RESOURCE_DEFINITION_KINDS)


def test_data_resource_kind_mapping_is_explicit_and_fail_closed() -> None:
    assert resource_definition_kind_for_data_resource("tag") == "registry_tag"
    assert resource_definition_kind_for_data_resource("item tag") == "registry_tag"
    assert resource_definition_kind_for_data_resource("crafting recipe") == "crafting_recipe"
    assert resource_definition_kind_for_data_resource("smelting") == "smelting_recipe"
    assert resource_definition_kind_for_data_resource("ship blueprint db") is None
    assert resource_definition_kind_for_data_resource("code registry") is None


def test_resource_definition_without_concrete_target_is_not_created() -> None:
    entities: dict[str, dict] = {}
    created = _materialize_authored_resource_definitions(
        entities,
        {
            "data_resources": [{
                "kind": "tag",
                "purpose": "ship blueprint tag",
                "owner": "space_mode",
            }]
        },
        [_owned("gameplay")],
    )

    assert created == ()
    assert entities == {}


def test_registry_constraint_never_invents_registry_tag() -> None:
    entities = {
        "ship_blueprint": _primary("item", "ship_blueprint"),
    }
    created = _materialize_authored_resource_definitions(
        entities,
        {
            "registries": [{
                "purpose": "ship blueprint db",
                "identifier": "ship_blueprint_registry",
                "binding_requirement": "bind without inventing a tag",
            }]
        },
        [_owned("gameplay")],
    )

    assert created == ()
    assert set(entities) == {"ship_blueprint"}


def test_explicit_tag_is_derived_only_after_concrete_member_exists() -> None:
    entities = {
        "moon_ore": _primary("item", "moon_ore"),
    }
    created = _materialize_authored_resource_definitions(
        entities,
        {
            "data_resources": [{
                "kind": "tag",
                "purpose": "ore resource metadata",
                "owner": "space_mode",
            }]
        },
        [_owned("gameplay")],
    )

    assert len(created) == 1
    node = entities[created[0]]
    assert node["kind"] == "registry_tag"
    assert node["host_derived_resource_definition"] is True
    assert node["requirement_refs"] == ["gameplay"]


def test_recipe_definitions_are_derived_only_with_item_targets() -> None:
    entities = {
        "raw_alloy": _primary("item", "raw_alloy"),
    }
    created = _materialize_authored_resource_definitions(
        entities,
        {
            "data_resources": [
                {
                    "kind": "crafting recipe",
                    "purpose": "assemble alloy",
                    "owner": "alloy",
                },
                {
                    "kind": "smelting recipe",
                    "purpose": "refine alloy",
                    "owner": "alloy",
                },
            ]
        },
        [_owned("gameplay")],
    )

    assert {entities[eid]["kind"] for eid in created} == {
        "crafting_recipe",
        "smelting_recipe",
    }


def test_resource_nodes_never_create_synthetic_requirement_ids() -> None:
    entities = {
        "raw_alloy": _primary("item", "raw_alloy"),
    }
    created = _materialize_authored_resource_definitions(
        entities,
        {
            "data_resources": [{
                "kind": "tag",
                "purpose": "alloy grouping",
                "owner": "alloy",
            }]
        },
        [_owned("content_assets_a"), _owned("content_interactions_b")],
    )

    node = entities[created[0]]
    assert node["requirement_refs"] == [
        "content_assets_a",
        "content_interactions_b",
    ]
    assert all(not ref.startswith("resource_") for ref in node["requirement_refs"])

def test_registry_tag_native_fallback_uses_normalized_resource_ids() -> None:
    node = _primary("registry_tag", "moon_ore_tag")
    config = _native_resource_module_config(
        FactType.REGISTRY_TAG,
        {
            "registry_kind": "item",
            "members": ["space:moon_ore"],
            "resource_references": ["space:moon_ore"],
        },
        node,
    )

    assert config["registry"] == "items"
    assert config["values"] == ["space:moon_ore"]
    assert config["replace"] is False

    validate_extended_module_contract(
        ProductionModule("moon_ore_tag", "tag", config)
    )



def test_ambiguous_resource_kind_uses_exact_original_requirement_and_typed_selector(
    monkeypatch,
) -> None:
    from types import SimpleNamespace
    from minecraft_mod_ai import fixed_template_generation

    entities = {"ingot": _primary("item", "ingot")}
    evidence = []
    def choose(_router, role, messages, **kwargs):
        assert role == "planner"
        schema = kwargs["response_schema"]
        assert set(schema["properties"]["kind"]["enum"]) == {
            "none", "crafting_recipe", "smelting_recipe", "registry_tag",
            "recipe_collection",
        }
        source = __import__("json").loads(messages[1]["content"])
        assert source["original_requirement_id"] == "req-one"
        assert source["original_requirement"] == "Forge one alloy recipe from materials."
        assert source["canonical_data_record"]["kind"] == "registry"
        assert source["existing_concrete_targets"][0]["entity_id"] == "ingot"
        evidence.append(source)
        return {"kind": "crafting_recipe"}
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", choose)
    progress = {}
    def checkpoint(key, value):
        progress[key] = value

    row = {
        "kind": "registry", "purpose": "A concrete recipe definition",
        "owner": "forged_alloy", "source_requirement_id": "req-one",
    }
    selected = _materialize_authored_resource_definitions(
        entities, {"data_resources": [row]},
        [{"requirement_id": "req-one", "requirement":
          "Forge one alloy recipe from materials."}],
        router=SimpleNamespace(generate_text=lambda *a, **k: None),
        progress=progress, checkpoint=checkpoint,
    )
    assert len(selected) == 1
    assert entities[selected[0]]["kind"] == "crafting_recipe"
    assert entities[selected[0]]["source_resource_record_index"] == 0
    assert len(evidence) == 1
    assert len(progress) == 1
    # The original evidence and output are bound to one checkpoint. A re-run
    # never reclassifies from fresh prose or model randomness.
    replay = _materialize_authored_resource_definitions(
        {"ingot": _primary("item", "ingot")}, {"data_resources": [row]},
        [{"requirement_id": "req-one", "requirement":
          "Forge one alloy recipe from materials."}],
        router=SimpleNamespace(generate_text=lambda *a, **k: None),
        progress=progress, checkpoint=checkpoint,
    )
    assert len(replay) == 1
    assert len(evidence) == 1


def test_ambiguous_data_without_exact_source_owner_never_invents_recipe(
    monkeypatch,
) -> None:
    from types import SimpleNamespace
    from minecraft_mod_ai import fixed_template_generation

    def impossible(*args, **kwargs):
        raise AssertionError("No source owner, no classification call")
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value", impossible,
    )
    entities = {"ingot": _primary("item", "ingot")}
    created = _materialize_authored_resource_definitions(
        entities,
        {"data_resources": [{
            "kind": "registry", "purpose": "Internal source catalog",
            "owner": "system",
        }]},
        [_owned("one")],
        router=SimpleNamespace(generate_text=lambda *a, **k: None),
    )
    assert created == ()
    assert set(entities) == {"ingot"}


def test_ambiguous_data_selector_may_reject_unproven_single_recipe(
    monkeypatch,
) -> None:
    from types import SimpleNamespace
    from minecraft_mod_ai import fixed_template_generation

    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *a, **k: {"kind": "none"},
    )
    entities = {"ingot": _primary("item", "ingot")}
    created = _materialize_authored_resource_definitions(
        entities,
        {"data_resources": [{
            "kind": "registry", "purpose": "A collection of unspecified records",
            "owner": "system", "source_requirement_id": "one",
        }]},
        [_owned("one")],
        router=SimpleNamespace(generate_text=lambda *a, **k: None),
    )
    assert created == ()
    assert set(entities) == {"ingot"}


def test_typed_ambiguous_resource_reaches_coverage_only_with_proven_facts(
    monkeypatch,
) -> None:
    from types import SimpleNamespace
    from minecraft_mod_ai import content_design_graph, fixed_template_generation
    from minecraft_mod_ai.authored_content_contract import (
        content_owned_refs, content_request_catalog,
    )
    from minecraft_mod_ai.complete_planner import _serialize_content_design
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS

    prompt = "Group one new ingot under a named item tag."
    specification = {key: [] for key in DETAIL_RECORDS["resources_and_ui"]}
    specification["inapplicable_concerns"] = []
    specification["data_resources"] = [{
        "kind": "registry", "purpose": "Named ingot tag resource",
        "owner": "ingot", "source_requirement_id": "ingot_owner",
    }]
    sections = {
        "resources_and_ui": {
            "specification": specification, "constraint_evidence_refs": [],
        },
    }
    scope = {
        "requirements": [{
            "requirement_id": "ingot_owner", "statement": prompt,
        }],
    }
    monkeypatch.setattr(
        fixed_template_generation, "generate_fixed_template_value",
        lambda *a, **k: {"kind": "registry_tag"},
    )
    def records(_router, identifier, *, context, **kwargs):
        if identifier == "design/content_entity":
            return {"records": [{
                "entity_id": "ingot", "kind": "item", "role": "Ingot",
            }]}
        if identifier == "design/content_relation":
            tag = next(
                n for n in context["entities"] if n["kind"] == "registry_tag"
            )
            return {"records": [{
                "relation_type": "contains", "source_id": tag["entity_id"],
                "target_id": "ingot",
            }]}
        if identifier == "design/content_property" and context["entity"]["kind"] == "item":
            return {"records": [
                {"property": "display_name", "value": "Ingot"},
                {"property": "main_color", "value": "#442233"},
                {"property": "shape", "value": "square"},
            ]}
        return {"records": []}
    monkeypatch.setattr(content_design_graph, "run_record_template", records)
    design = _serialize_content_design(content_design_graph.compile_content_graph(
        prompt,
        SimpleNamespace(generate_text=lambda *a, **k: None),
        request_catalog=content_request_catalog(sections, request_scope=scope),
        mod_id="ingotmod",
    ))
    tag = next(
        node for node in design["_content_entities"]
        if node["kind"] == "registry_tag"
    )
    assert tag["typed_resource_selection_v1"] == "registry_tag"
    assert content_owned_refs(sections, design) == {
        "resources_and_ui.data_resources",
    }
    # A standalone classification cannot prove an implemented tag: the
    # registered resource fact + exact owned module and relation must survive.
    without_fact = __import__("copy").deepcopy(design)
    without_fact["_implementation_facts"] = [
        row for row in without_fact["_implementation_facts"]
        if row["fact_type"] != "REGISTRY_TAG"
    ]
    assert content_owned_refs(sections, without_fact) == set()


def test_source_owned_recipe_collection_materializes_each_valid_input_and_output(monkeypatch):
    from types import SimpleNamespace
    from minecraft_mod_ai import fixed_template_generation

    calls = []
    def author(_router, role, messages, **kwargs):
        if "kind" in kwargs["response_schema"]["properties"]:
            return {"kind": "recipe_collection"}
        calls.append(kwargs["response_schema"])
        return {"role": "recipe_collection", "recipes": [{
            "recipe_id": "baked_apple_recipe",
            "kind": "smelting_recipe",
            "ingredients": ["raw_apple"],
            "result": "baked_apple",
        }]}
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", author)
    original = {"raw_apple": _primary("item", "raw_apple"),
                "baked_apple": _primary("item", "baked_apple")}
    row = {"kind": "registry", "purpose": "A source-owned group of recipes",
           "owner": "kitchen", "source_requirement_id": "cooking-feature"}
    owned = [{"requirement_id": "cooking-feature",
              "requirement": "Cook fruit into the corresponding meals."}]
    progress = {}
    def checkpoint(identity, value):
        progress[identity] = value
    created = _materialize_authored_resource_definitions(
        original, {"data_resources": [row]}, owned,
        router=SimpleNamespace(generate_text=lambda *a, **kw: None),
        progress=progress, checkpoint=checkpoint,
    )
    assert len(created) == 1 and len(calls) == 1
    recipe = original[created[0]]
    assert recipe["kind"] == "smelting_recipe"
    assert recipe["source_resource_record_index"] == 0
    assert recipe["recipe_collection_links"] == [
        {"relation_type": "consumes", "source_id": created[0],
         "target_id": "raw_apple"},
        {"relation_type": "produces", "source_id": created[0],
         "target_id": "baked_apple"},
    ]
    # An accepted, source-identity-bound recipe is replayed, never guessed.
    second = {"raw_apple": _primary("item", "raw_apple"),
              "baked_apple": _primary("item", "baked_apple")}
    again = _materialize_authored_resource_definitions(
        second, {"data_resources": [row]}, owned,
        router=SimpleNamespace(generate_text=lambda *a, **kw: None),
        progress=progress, checkpoint=checkpoint,
    )
    assert again == created and len(calls) == 1


def test_source_recipe_collection_fails_closed_on_unowned_item(monkeypatch):
    from types import SimpleNamespace
    import pytest
    from minecraft_mod_ai import fixed_template_generation

    def wrong(_router, role, messages, **kwargs):
        if "kind" in kwargs["response_schema"]["properties"]:
            return {"kind": "recipe_collection"}
        return {"role": "recipe_collection", "recipes": [{
            "recipe_id": "invalid_item_recipe", "kind": "smelting_recipe",
            "ingredients": ["unregistered_item"], "result": "baked_apple",
        }]}
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", wrong)
    with pytest.raises(ValueError, match="SOURCE_RECIPE_COLLECTION_OWNERSHIP_INVALID"):
        _materialize_authored_resource_definitions(
            {"baked_apple": _primary("item", "baked_apple")},
            {"data_resources": [{
                "kind": "registry", "purpose": "Recipes",
                "source_requirement_id": "cooking-feature",
            }]},
            [{"requirement_id": "cooking-feature", "requirement": "Cook fruit"}],
            router=SimpleNamespace(generate_text=lambda *a, **kw: None),
        )


def test_source_recipe_collection_enters_actual_resource_lowering(monkeypatch):
    from types import SimpleNamespace
    from minecraft_mod_ai import content_design_graph, fixed_template_generation

    def choose(_router, role, messages, **kwargs):
        if "kind" in kwargs["response_schema"]["properties"]:
            return {"kind": "recipe_collection"}
        return {"role": "recipe_collection", "recipes": [{
            "recipe_id": "baked_apple_recipe", "kind": "smelting_recipe",
            "ingredients": ["raw_apple"], "result": "baked_apple",
        }]}
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", choose)

    def records(_router, identifier, *, context, **kwargs):
        if identifier == "design/content_entity":
            return {"records": [
                {"entity_id": "raw_apple", "kind": "item", "role": "raw apple"},
                {"entity_id": "baked_apple", "kind": "item", "role": "baked apple"},
            ]}
        if identifier == "design/content_relation":
            return {"records": []}
        if identifier == "design/decision":
            return {"records": []}
        if identifier == "design/content_property":
            kind = context["entity"]["kind"]
            if kind == "item":
                props = {
                    "display_name": context["entity"]["entity_id"],
                    "main_color": "#AA8800", "shape": "food",
                }
            elif kind == "smelting_recipe":
                props = {"cooking_type": "smelting",
                         "experience": "0.1", "cookingtime": "200"}
            else:
                raise AssertionError(kind)
            return {"records": [
                {"property": key, "value": value}
                for key, value in props.items()
            ]}
        raise AssertionError(identifier)
    monkeypatch.setattr(content_design_graph, "run_record_template", records)
    prompt = "Cook fruit into baked meals."
    graph = content_design_graph.compile_content_graph(
        prompt, SimpleNamespace(generate_text=lambda *a, **kw: None),
        request_catalog={
            "requirements": [{"requirement_id": "cooking-feature",
                              "statement": prompt}],
            "host_constraints": {"data_resources": [{
                "kind": "registry", "purpose": "Collection of cooking recipes",
                "owner": "kitchen", "source_requirement_id": "cooking-feature",
            }]},
        }, mod_id="food",
    )
    recipes = [
        mod for mod in graph["modules"] if mod.kind == "recipe"
    ]
    assert len(recipes) == 1
    assert recipes[0].config["json"]["ingredient"] == "food:raw_apple"
    assert recipes[0].config["json"]["result"] == {
        "id": "food:baked_apple", "count": 1,
    }
    validate_extended_module_contract(recipes[0])
    from minecraft_mod_ai.extended_content_generator import _data_only_resource
    rendered = _data_only_resource("food", recipes[0].module_id,
                                   "recipe", recipes[0].config)
    assert len(rendered) == 1
    assert next(iter(rendered)).startswith("src/main/resources/data/food/recipe/")


def test_multi_recipe_collection_claims_coverage_only_when_every_artifact_is_present(monkeypatch):
    """The owner is an entire collection, never an arbitrary single recipe."""
    from copy import deepcopy
    from types import SimpleNamespace
    from minecraft_mod_ai import content_design_graph, fixed_template_generation
    from minecraft_mod_ai.authored_content_contract import (
        content_owned_refs, content_request_catalog,
    )
    from minecraft_mod_ai.complete_planner import _serialize_content_design
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS

    prompt = "Bake fruit into the two named cooked dishes."
    row = {
        "kind": "recipe collection", "purpose": "Individual cooking recipes for both dishes",
        "owner": "kitchen", "source_requirement_id": "cooking-feature",
    }
    spec = {key: [] for key in DETAIL_RECORDS["resources_and_ui"]}
    spec["inapplicable_concerns"] = []
    spec["data_resources"] = [row]
    sections = {
        "resources_and_ui": {
            "specification": spec, "constraint_evidence_refs": [],
        },
    }
    scope = {
        "requirements": [{
            "requirement_id": "cooking-feature", "statement": prompt,
            "implementation_role": "gameplay",
        }],
    }

    def choose(_router, role, messages, **kwargs):
        if "kind" in kwargs["response_schema"]["properties"]:
            return {"kind": "recipe_collection"}
        return {"role": "recipe_collection", "recipes": [
            {"recipe_id": "baked_apple_recipe",
             "kind": "smelting_recipe", "ingredients": ["raw_apple"],
             "result": "baked_apple"},
            {"recipe_id": "baked_pear_recipe",
             "kind": "smelting_recipe", "ingredients": ["raw_pear"],
             "result": "baked_pear"},
        ]}
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", choose)

    def records(_router, identifier, *, context, **kwargs):
        if identifier == "design/content_entity":
            rows = [
                {"entity_id": name, "kind": "item", "role": name}
                for name in ["raw_apple", "baked_apple", "raw_pear", "baked_pear"]
            ]
        elif identifier in {"design/content_relation", "design/decision"}:
            rows = []
        elif identifier == "design/content_property":
            node = context["entity"]
            if node["kind"] == "item":
                props = {
                    "display_name": node["entity_id"],
                    "main_color": "#BB8833", "shape": "food",
                }
            else:
                assert node["kind"] == "smelting_recipe"
                props = {
                    "cooking_type": "smelting",
                    "experience": "0.1", "cookingtime": "200",
                }
            rows = [
                {"property": name, "value": value} for name, value in props.items()
            ]
        else:
            raise AssertionError(identifier)
        return {"records": rows}

    monkeypatch.setattr(content_design_graph, "run_record_template", records)
    plan = content_request_catalog(
        sections, requested_prompt=prompt, request_scope=scope,
    )
    graph = _serialize_content_design(content_design_graph.compile_content_graph(
        prompt,
        SimpleNamespace(generate_text=lambda *a, **kw: None),
        request_catalog=plan, mod_id="food",
    ))
    recipes = [
        node for node in graph["_content_entities"]
        if node["kind"] == "smelting_recipe"
    ]
    assert len(recipes) == 2
    assert content_owned_refs(sections, graph) == {
        "resources_and_ui.data_resources",
    }
    assert len({
        node["source_recipe_collection_receipt_sha256"] for node in recipes
    }) == 1

    # A mixed registry is NOT entirely implemented by one recipe collection:
    # other source-owned roster, world or UI data can still be missing.
    mixed_sections = deepcopy(sections)
    mixed_sections["resources_and_ui"]["specification"]["data_resources"][0][
        "kind"] = "registry"
    mixed_plan = content_request_catalog(
        mixed_sections, requested_prompt=prompt, request_scope=scope,
    )
    mixed_graph = _serialize_content_design(content_design_graph.compile_content_graph(
        prompt,
        SimpleNamespace(generate_text=lambda *a, **kw: None),
        request_catalog=mixed_plan, mod_id="food",
    ))
    assert len([
        node for node in mixed_graph["_content_entities"]
        if node["kind"] == "smelting_recipe"
    ]) == 2
    assert content_owned_refs(mixed_sections, mixed_graph) == set()

    broken = deepcopy(graph)
    removed = recipes[0]["entity_id"]
    broken["_content_entities"] = [
        node for node in broken["_content_entities"]
        if node["entity_id"] != removed
    ]
    broken["modules"] = [
        node for node in broken["modules"] if node["module_id"] != removed
    ]
    broken["_implementation_facts"] = [
        fact for fact in broken["_implementation_facts"]
        if fact["subject"] != removed
    ]
    broken["_content_relations"] = [
        edge for edge in broken["_content_relations"]
        if edge["source_id"] != removed
    ]
    assert content_owned_refs(sections, broken) == set()

    broken = deepcopy(graph)
    broken["_content_relations"] = [
        edge for edge in broken["_content_relations"]
        if not (edge["source_id"] == removed and edge["relation_type"] == "produces")
    ]
    assert content_owned_refs(sections, broken) == set()

    broken = deepcopy(graph)
    module = next(
        m for m in broken["modules"] if m["module_id"] == removed
    )
    module["config"]["json"]["result"]["id"] = "food:wrong_dish"
    assert content_owned_refs(sections, broken) == set()

    broken = deepcopy(graph)
    broken["_implementation_facts"] = [
        fact for fact in broken["_implementation_facts"]
        if fact["subject"] != removed
    ]
    assert content_owned_refs(sections, broken) == set()

    broken = deepcopy(graph)
    selected = next(
        node for node in broken["_content_entities"]
        if node["entity_id"] == removed
    )
    selected["source_recipe_collection_member_ids"] = [removed]
    assert content_owned_refs(sections, broken) == set()

    broken = deepcopy(graph)
    broken["modules"] = [
        module for module in broken["modules"]
        if module["module_id"] != "raw_apple"
    ]
    assert content_owned_refs(sections, broken) == set()

    broken = deepcopy(graph)
    broken["_implementation_facts"] = [
        fact for fact in broken["_implementation_facts"]
        if fact["subject"] != "baked_apple"
    ]
    assert content_owned_refs(sections, broken) == set()


def test_item_only_design_cannot_waive_source_owned_recipe_or_registry_resources():
    """Original failure: twenty passive items and zero executable recipes."""
    from minecraft_mod_ai.authored_content_contract import content_owned_refs
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS

    row = {
        "kind": "registry", "purpose": "source-owned resource definitions",
        "owner": "world", "source_requirement_id": "feature",
    }
    specification = {key: [] for key in DETAIL_RECORDS["resources_and_ui"]}
    specification["inapplicable_concerns"] = []
    specification["data_resources"] = [row]
    sections = {
        "resources_and_ui": {
            "specification": specification, "constraint_evidence_refs": [],
        },
    }
    design = {
        "_mod_id": "realmod",
        "_content_entities": [
            {"entity_id": "output_item", "kind": "item",
             "requirement_refs": ["resource_work"]},
        ],
        "_implementation_facts": [
            {"subject": "output_item", "fact_type": "ITEM_EXISTS"},
        ],
        "modules": [
            {"module_id": "output_item", "kind": "item",
             "config": {"requirement_refs": ["resource_work"]}},
        ],
        "_content_requirements": [{
            "coverage_ref": "resources_and_ui.data_resources",
            "requirement_id": "resource_work",
            "source_records": [row],
        }],
        "_content_relations": [],
    }
    # No receipt for an actual data resource, regardless of how many passive
    # item modules happen to carry its requirement ID.
    assert content_owned_refs(sections, design) == set()
