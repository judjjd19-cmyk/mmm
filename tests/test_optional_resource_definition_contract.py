from __future__ import annotations


def _output_page(messages, properties, selected):
    import json
    candidates = json.loads(messages[-1]["content"])["materialized_item_targets"]
    assert len(candidates) <= 4
    assert set(properties) == {item["slot"] for item in candidates}
    assert all(field == {"type": "boolean"} for field in properties.values())
    return {item["slot"]: item["index"] in selected for item in candidates}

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


def test_recipe_definitions_require_source_owned_conversion_not_just_item_targets() -> None:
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

    assert created == ()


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

    entities = {"ingot": _primary("item", "ingot"), "ore": _primary("item", "ore")}
    evidence = []
    def choose(_router, role, messages, **kwargs):
        assert role == "planner"
        schema = kwargs["response_schema"]
        if "p0" in schema["properties"]:
            return _output_page(messages, schema["properties"], {0})
        if "recipes" in schema["properties"]:
            return {"recipes": [{
                "kind": "crafting_recipe", "execution_owner": "vanilla_recipe",
                "ingredients": [1],
            }]}
        assert set(schema["properties"]["kind"]["enum"]) == {
            "none", "crafting_recipe", "smelting_recipe",
            "recipe_collection", "recipe_components", "runtime_conversion",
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
    assert len(progress) == 2
    # The original evidence and output are bound to one checkpoint. A re-run
    # never reclassifies from fresh prose or model randomness.
    replay = _materialize_authored_resource_definitions(
        {"ingot": _primary("item", "ingot"), "ore": _primary("item", "ore")}, {"data_resources": [row]},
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


def test_declared_tag_reaches_coverage_only_with_proven_facts(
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
        "kind": "item_tag", "purpose": "Named ingot tag resource",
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
    assert tag["kind"] == "registry_tag"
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
    legacy = __import__("copy").deepcopy(design)
    source_row = specification["data_resources"][0]
    source_row["kind"] = "registry"
    from minecraft_mod_ai.authored_content_contract import data_resource_source_json
    import hashlib
    serialized = data_resource_source_json(source_row)
    for node in legacy["_content_entities"]:
        if node["entity_id"] == tag["entity_id"]:
            node["source_resource_record_sha256"] = hashlib.sha256(serialized.encode()).hexdigest()
            node["typed_resource_selection_v1"] = "registry_tag"
    for fact in legacy["_implementation_facts"]:
        if fact["subject"] == tag["entity_id"]:
            fact["source_clause"] = serialized
    assert content_owned_refs(sections, legacy) == set()


def test_source_owned_recipe_collection_materializes_each_valid_input_and_output(monkeypatch):
    from types import SimpleNamespace
    from minecraft_mod_ai import fixed_template_generation

    calls = []
    def author(_router, role, messages, **kwargs):
        if "kind" in kwargs["response_schema"]["properties"]:
            return {"kind": "recipe_collection"}
        if "p0" in kwargs["response_schema"]["properties"]:
            return _output_page(messages, kwargs["response_schema"]["properties"], {0})
        calls.append(kwargs["response_schema"])
        return {"recipes": [{
            "kind": "smelting_recipe", "execution_owner": "vanilla_recipe",
            "ingredients": [1],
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


def test_source_recipe_collection_fails_closed_on_unowned_item():
    from types import SimpleNamespace
    import pytest
    from minecraft_mod_ai.structured_output import StructuredOutputValidationError

    def wrong(role, messages, **kwargs):
        if "kind" in kwargs["response_schema"]["properties"]:
            return '{"kind":"recipe_collection"}'
        if "p0" in kwargs["response_schema"]["properties"]:
            return __import__("json").dumps(_output_page(messages, kwargs["response_schema"]["properties"], {0}))
        return '{"recipes":[{"kind":"smelting_recipe","execution_owner":"vanilla_recipe","ingredients":[3]}]}'

    with pytest.raises(StructuredOutputValidationError):
        _materialize_authored_resource_definitions(
            {"baked_apple": _primary("item", "baked_apple"), "raw_apple": _primary("item", "raw_apple")},
            {"data_resources": [{
                "kind": "registry", "purpose": "Recipes",
                "source_requirement_id": "cooking-feature",
            }]},
            [{"requirement_id": "cooking-feature", "requirement": "Cook fruit"}],
            router=SimpleNamespace(generate_text=wrong),
        )


def test_source_recipe_collection_enters_actual_resource_lowering(monkeypatch):
    from types import SimpleNamespace
    from minecraft_mod_ai import (
        content_design_graph, design_record_runtime, fixed_template_generation,
    )

    def choose(_router, role, messages, **kwargs):
        if "kind" in kwargs["response_schema"]["properties"]:
            return {"kind": "recipe_collection"}
        if "p0" in kwargs["response_schema"]["properties"]:
            return _output_page(messages, kwargs["response_schema"]["properties"], {0})
        return {"recipes": [{
            "kind": "smelting_recipe", "execution_owner": "vanilla_recipe", "ingredients": [1],
        }, {
            "kind": "crafting_recipe", "execution_owner": "vanilla_recipe", "ingredients": [1, 1],
        }]}
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", choose)

    relation_template = content_design_graph.run_record_template
    extra_recipe_selections = []

    def select_relation(_router, _role, _messages, *, response_schema, **_kwargs):
        fields = response_schema["properties"]
        if "output_id" in fields:
            extra_recipe_selections.append("output_id")
            if "mode" in fields:
                return {"mode": "shapeless", "output_id": "raw_apple"}
            return {"ingredient_id": "baked_apple", "output_id": "raw_apple"}
        if "count" in fields:
            return {"count": 1}
        if "id" in fields:
            return {"id": "baked_apple"}
        assert all(field["type"] == "boolean" for field in fields.values())
        return dict.fromkeys(fields, False)

    monkeypatch.setattr(design_record_runtime, "generate_fixed_template_value", select_relation)

    def records(_router, identifier, *, context, **kwargs):
        if identifier == "design/content_entity":
            return {"records": [
                {"entity_id": "raw_apple", "kind": "item", "role": "raw apple"},
                {"entity_id": "baked_apple", "kind": "item", "role": "baked apple"},
            ]}
        if identifier == "design/content_relation":
            return relation_template(_router, identifier, context=context, **kwargs)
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
            elif kind == "crafting_recipe":
                props = {"count": "1"}
            else:
                raise AssertionError(kind)
            return {"records": [
                {"property": key, "value": value}
                for key, value in props.items()
            ]}
        raise AssertionError(identifier)
    monkeypatch.setattr(content_design_graph, "run_record_template", records)
    prompt = "Cook fruit into baked meals."
    source_rows = [{"kind": "registry", "purpose": "Collection of cooking recipes",
                    "owner": "kitchen", "source_requirement_id": "cooking-feature"}]
    graph = content_design_graph.compile_content_graph(
        prompt, SimpleNamespace(generate_text=lambda *a, **kw: None),
        request_catalog={
            "requirements": [{"requirement_id": "cooking-feature",
                              "statement": prompt}],
            "host_constraints": {"data_resources": source_rows},
        }, mod_id="food",
    )
    assert not extra_recipe_selections
    recipes = [
        mod for mod in graph["modules"] if mod.kind == "recipe"
    ]
    assert len(recipes) == 2
    cooked = next(recipe for recipe in recipes if "ingredient" in recipe.config["json"])
    crafted = next(recipe for recipe in recipes if "ingredients" in recipe.config["json"])
    assert crafted.config["json"]["ingredients"] == ["food:raw_apple", "food:raw_apple"]
    assert cooked.config["json"]["ingredient"] == "food:raw_apple"
    assert cooked.config["json"]["result"] == {
        "id": "food:baked_apple", "count": 1,
    }
    validate_extended_module_contract(cooked)
    from minecraft_mod_ai.extended_content_generator import _data_only_resource
    rendered = _data_only_resource("food", cooked.module_id, "recipe", cooked.config)
    assert len(rendered) == 1
    assert next(iter(rendered)).startswith("src/main/resources/data/food/recipe/")
    from minecraft_mod_ai.complete_planner import _serialize_content_design
    from minecraft_mod_ai.authored_content_contract import materialized_data_resource_indices

    design = _serialize_content_design(graph)
    assert materialized_data_resource_indices(source_rows, design) == {0}
    design["modules"] = [row for row in design["modules"] if row["module_id"] != cooked.module_id]
    assert not materialized_data_resource_indices(source_rows, design)

def test_mixed_recipe_collection_preserves_runtime_record_and_emits_only_native_conversion(monkeypatch):
    from types import SimpleNamespace
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.source_recipe_collection import materialize_recipe_collection

    def author(*args, **kwargs):
        import json
        if "p0" in kwargs["response_schema"]["properties"]:
            return _output_page(args[2], kwargs["response_schema"]["properties"], {1, 2})
        idx = json.loads(args[2][-1]["content"])["fixed_result"]["index"]
        return {"recipes": [{"kind": "crafting_recipe" if idx == 1 else "smelting_recipe",
            "execution_owner": "runtime_action" if idx == 1 else "vanilla_recipe",
            "ingredients": [0]}]}
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", author)
    entities = {name: _primary("item", name) for name in ("a_raw", "b_guarded", "c_plain")}
    row = {"kind": "registry", "purpose": "Guarded and independent conversions",
           "source_requirement_id": "feature", "owner": "feature"}
    progress = {}
    recipes = materialize_recipe_collection(row, "Some conversions require an action; others use a furnace.",
        entities, source_record_index=0, router=SimpleNamespace(generate_text=lambda *a: None),
        progress=progress)
    assert len(recipes) == 1
    assert recipes[0]["kind"] == "smelting_recipe"
    assert "recipe_collection_size" not in recipes[0]
    assert recipes[0]["recipe_collection_links"][-1]["target_id"] == "c_plain"
    assert next(iter(progress.values()))["recipes"][0]["execution_owner"] == "runtime_action"


def test_runtime_conversion_record_transfers_exact_ids_without_native_recipe(monkeypatch):
    from minecraft_mod_ai import source_recipe_collection as recipes
    from minecraft_mod_ai import fixed_template_generation
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value",
        lambda *a, **k: _output_page(a[2], k["response_schema"]["properties"], {1}) if "p0" in k["response_schema"]["properties"] else {"recipes": [{
            "kind": "crafting_recipe", "execution_owner": "runtime_action",
            "ingredients": [0, 0]}]})
    class Router:
        def generate_text(self): pass
    row = {"kind": "mapping", "purpose": "ingredient conversion", "owner": "processor",
           "source_requirement_id": "feature"}
    entities = {name: {"entity_id": name, "kind": "item", "role": name}
                for name in ("a_input", "b_output")}
    transfers = {}
    assert recipes.materialize_recipe_collection(
        row, "Convert input when the player activates the machine", entities,
        source_record_index=0, router=Router(), runtime_conversions=transfers) == []
    design = {"_runtime_item_conversions": transfers, "_content_entities": list(entities.values())}
    augmented = recipes.runtime_conversion_record(row, 0, design)
    assert list(augmented["runtime_conversion_table"].values()) == [
        {"ingredients": ["a_input", "a_input"], "result": "b_output"}]
    assert "source_value" not in augmented


def test_empty_optional_conversion_collection_retains_original_owner(monkeypatch):
    from types import SimpleNamespace
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.source_recipe_collection import materialize_recipe_collection
    row = {"kind": "registry", "purpose": "Authoritative catalog and live action registry",
           "owner": "controller", "source_requirement_id": "req"}
    entities = {"input": _primary("item", "input"), "output": _primary("item", "output")}
    calls = []
    def author(*a, **kw):
        schema = kw["response_schema"]
        calls.append(schema)
        return _output_page(a[2], schema["properties"], set())
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", author)
    progress = {}
    conversions = {}
    kwargs = dict(source_record_index=0, router=SimpleNamespace(generate_text=lambda: None),
                  progress=progress, runtime_conversions=conversions)
    assert materialize_recipe_collection(row, "Unlock items through a live controller", entities, **kwargs) == []
    first_calls = len(calls)
    assert first_calls > 0
    assert materialize_recipe_collection(row, "Unlock items through a live controller", entities, **kwargs) == []
    assert len(calls) == first_calls
    assert not conversions
    assert list(progress.values()) == [{"recipes": []}]


def test_live_registry_conversion_does_not_publish_unguarded_native_recipe(monkeypatch):
    from types import SimpleNamespace
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.content_design_graph import _materialize_authored_resource_definitions
    calls = []
    def author(*a, **kw):
        schema = kw["response_schema"]
        if "kind" in schema["properties"]:
            return {"kind": "recipe_collection"}
        if "p0" in schema["properties"]:
            return _output_page(a[2], schema["properties"], {1})
        owners = schema["properties"]["recipes"]["items"]["properties"]["execution_owner"]["enum"]
        assert owners == ["runtime_action"]
        calls.append(owners)
        return {"recipes":[{"kind":"crafting_recipe","execution_owner":"runtime_action","ingredients":[0]}]}
    monkeypatch.setattr(fixed_template_generation, "generate_fixed_template_value", author)
    entities = {"a_input": _primary("item", "a_input"), "b_output": _primary("item","b_output")}
    row = {"kind":"registry", "purpose":"conversion registry", "owner":"processor","source_requirement_id":"r"}
    transfers = {}
    result = _materialize_authored_resource_definitions(
        entities, {"data_resources":[row], "resource_execution_behaviors":[
            {"requirement_id":"r", "runtime_state_reads":["machine energy"], "runtime_state_writes":[]}]},
        [{"requirement_id":"r", "requirement":"Convert resources using a charged machine."}],
        router=SimpleNamespace(generate_text=lambda:None), runtime_conversions=transfers)
    assert result == ()
    assert calls == [["runtime_action"]]
    assert transfers["0"][0]["ingredients"] == ["a_input"]
    assert transfers["0"][0]["result"] == "b_output"


def test_resource_catalog_preserves_execution_evidence_from_actual_worksheet_shape(monkeypatch):
    import json
    from types import SimpleNamespace
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.authored_content_contract import content_request_catalog
    # Request scope contains only the original feature, not derived behaviors.
    scope = {"requirements": [{"requirement_id":"r", "statement":"Process an item using a machine.",
                                "source_span":{"text":"Process an item using a machine."}}]}
    record = {"kind":"registry", "purpose":"Machine conversion registry", "owner":"processor",
              "source_requirement_id":"r"}
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
    action = {"trigger":"activate machine", "server_action":"When the machine has energy, "
              "consume the input item, spend energy, and produce the output item.",
              "client_feedback":"Processed item", "source_requirement_id":"r"}
    records = {key:[] for key in DETAIL_RECORDS["resources_and_ui"]}
    records["inapplicable_concerns"] = []
    records["data_resources"] = [record]
    records["interactions"] = [action]
    sections = {"resources_and_ui":{"specification":records, "constraint_evidence_refs":[]}}
    catalog = content_request_catalog(sections, request_scope=scope)
    constraints = catalog["host_constraints"]
    rows = constraints["resource_execution_behaviors"]
    assert rows[0]["record"] == action
    entities = {"a_input":_primary("item","a_input"), "b_output":_primary("item","b_output")}
    calls = []
    def author(router, role, messages, **kwargs):
        schema = kwargs["response_schema"]["properties"]
        context = json.loads(messages[-1]["content"])
        assert context["source_execution_behaviors"] == rows
        if "kind" in schema:
            # Even when the classifier selects a native family, runtime
            # authority still comes from the original execution conditions.
            return {"kind":"recipe_collection"}
        if "p0" in schema:
            return _output_page(messages, schema, {1})
        fields = schema["recipes"]["items"]["properties"]
        assert "result" not in fields
        assert fields["ingredients"]["items"]["enum"] == [0]
        assert fields["execution_owner"]["enum"] == ["runtime_action"]
        assert context["fixed_result"]["id"] == "b_output"
        calls.append(context["fixed_result"]["index"])
        return {"recipes":[{"kind":"crafting_recipe","execution_owner":"runtime_action","ingredients":[0]}]}
    monkeypatch.setattr(fixed_template_generation,"generate_fixed_template_value",author)
    transfers = {}
    created = _materialize_authored_resource_definitions(entities,constraints,
        [{"requirement_id":"r","requirement":"Process an item using a machine."}],
        router=SimpleNamespace(generate_text=lambda:None),runtime_conversions=transfers)
    assert not created
    assert calls == [1]
    assert transfers["0"][0]["result"] == "b_output"
    assert transfers["0"][0]["ingredients"] == ["a_input"]


def test_large_candidate_catalog_is_grouped_and_each_output_selected_once(monkeypatch):
    import json
    from types import SimpleNamespace
    from minecraft_mod_ai import fixed_template_generation
    from minecraft_mod_ai.source_recipe_collection import materialize_recipe_collection
    from minecraft_mod_ai.model_output_atomicity_contract import structured_output_token_ceiling
    entities = {}
    for role, owner in (("raw", "supply"), ("processed", "transform")):
        for i in range(10):
            name = f"{role}_{i}"
            entities[name] = {"kind":"item", "role":"primary_content_owner",
                              "source_clauses":[owner], "requirement_refs":[owner]}
    pages, outputs = [], []
    def author(router, role, messages, **kwargs):
        schema = kwargs["response_schema"]
        task = json.loads(messages[-1]["content"])
        if "p0" in schema["properties"]:
            targets = task["materialized_item_targets"]
            assert len(targets) <= 4
            group, = task["target_provenance_groups"]
            assert all(item["group"] == group["group"] for item in targets)
            response = {item["slot"]: group["requirement_refs"] == ["transform"] for item in targets}
            assert structured_output_token_ceiling(schema) >= len(json.dumps(response, indent=2))
            pages.extend(item["index"] for item in targets)
            return response
        fixed = task["fixed_result"]
        outputs.append(fixed["id"])
        source = next(item for item in task["materialized_item_targets"]
                      if item["id"] == fixed["id"].replace("processed", "raw"))
        assert fixed["index"] not in schema["properties"]["recipes"]["items"]["properties"]["ingredients"]["items"]["enum"]
        return {"recipes":[{"kind":"crafting_recipe","execution_owner":"runtime_action",
                            "ingredients":[source["index"]]}]}
    monkeypatch.setattr(fixed_template_generation,"generate_fixed_template_value",author)
    transfers = {}
    assert materialize_recipe_collection(
        {"kind":"registry","owner":"machine","purpose":"Processing table",
         "source_requirement_id":"transform"},
        "Process supplied materials into finished items.", entities,
        router=SimpleNamespace(generate_text=lambda: None), source_record_index=0,
        runtime_conversions=transfers,runtime_only=True) == []
    assert sorted(pages) == list(range(20))
    assert sorted(outputs) == [f"processed_{i}" for i in range(10)]
    assert len(transfers["0"]) == 10
