from __future__ import annotations

import pytest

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


@pytest.mark.parametrize("kind,ingredient_edges,expected", [
    ("shaped recipe", [
        {"relation_type": "key_0", "target_id": "rivet"},
        {"relation_type": "key_2", "target_id": "rivet"},
        {"relation_type": "key_4", "target_id": "brace"},
    ], {"pattern": ["0 2", " 4 ", "   "], "key": {"0": "metal:rivet", "2": "metal:rivet", "4": "metal:brace"}}),
    ("shapeless recipe", [
        {"relation_type": "consumes", "target_id": "rivet", "quantity": 2},
        {"relation_type": "consumes", "target_id": "brace", "quantity": 1},
    ], {"ingredients": ["metal:rivet", "metal:rivet", "metal:brace"]}),
])
def test_recipe_geometry_and_quantities_reach_executable_json(monkeypatch, tmp_path, kind, ingredient_edges, expected):
    import json

    from minecraft_mod_ai import content_design_graph
    from minecraft_mod_ai.artifact_expansion import expand_facts_to_jobs
    from minecraft_mod_ai.artifact_graph_executor import execute_artifact_graph
    from minecraft_mod_ai.artifact_ports import PortKind, PortRegistry, TypedPort
    from minecraft_mod_ai.host_version_catalog import host_target

    items = ("rivet", "brace", "frame")

    def records(_router, identifier, *, context, **_kwargs):
        if identifier == "design/content_entity":
            rows = [{"entity_id": item, "kind": "item", "role": item} for item in items]
        elif identifier == "design/content_relation":
            recipe = next(node["entity_id"] for node in context["entities"]
                          if node["kind"] == "crafting_recipe")
            rows = [{"source_id": recipe, **edge} for edge in (
                {"relation_type": "produces", "target_id": "frame"}, *ingredient_edges,
            )]
        elif identifier == "design/content_property":
            values = {"display_name": context["entity"]["role"], "main_color": "#456ABC",
                      "shape": "metal part", "count": "1"}
            rows = [{"property": key, "value": values[key]} for key in context["required_properties"]]
        else:
            rows = []
        return {"records": rows}

    monkeypatch.setattr(content_design_graph, "run_record_template", records)
    result = content_design_graph.compile_content_graph("Make a riveted frame", object(), mod_id="metal",
        request_catalog={"requirements": [{"requirement_id": "frame", "statement": "Make a frame"}],
            "host_constraints": {"data_resources": [{"kind": kind, "purpose": "assemble frame",
                "owner": "frame", "source_requirement_id": "frame"}]}})
    recipe = next(fact for fact in result["_implementation_facts"] if fact.fact_type == FactType.CRAFTING_RECIPE)
    ctx = host_target("26.2").version_context
    jobs = expand_facts_to_jobs([recipe], mod_id="metal", package_name="test.metal",
                               minecraft_version=ctx.minecraft, version_context=ctx)
    ports = PortRegistry()
    for item in items:
        ports.publish(TypedPort(f"{item}.registry_id", PortKind.REGISTRY_ID, "Item", f"metal:{item}", ctx.context_id))
    output = execute_artifact_graph(jobs, base_dir=tmp_path, port_registry=ports,
        context={"resolved_version_context": ctx.to_dict()})

    assert output["status"] == "PASS"
    resource = json.loads((tmp_path / jobs[0].target_path).read_text())
    assert {key: resource[key] for key in expected} == expected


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

