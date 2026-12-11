from __future__ import annotations

import pytest

from minecraft_mod_ai.authored_content_contract import (
    CONTENT_GRAPH_DRIVER_CONCERNS,
    CONTENT_GRAPH_HOST_CONSTRAINT_CONCERNS,
    content_owned_refs,
    content_request_catalog,
)
from minecraft_mod_ai.content_design_graph import SlotFillError, compile_content_graph
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS


def test_source_owned_atomic_mutation_stays_with_its_original_gameplay_feature():
    algorithm = {name: [] for name in DETAIL_RECORDS["algorithm"]}
    algorithm["atomic_mutations"] = [
        {"mutations": "Advance the active round", "commit": "Set the new round",
         "rollback": "Keep the previous round", "source_requirement_id": "round_clock"},
        {"mutations": "Charge the player", "commit": "Deliver the item",
         "rollback": "Restore the balance"},
    ]
    algorithm["inapplicable_concerns"] = []
    sections = {"algorithm": {"specification": algorithm, "constraint_evidence_refs": []}}
    scope = {"requirements": [{"requirement_id": "round_clock", "statement": "Run a round clock",
                               "implementation_role": "gameplay"}]}
    catalog = content_request_catalog(sections, requested_prompt="round clock", request_scope=scope)
    assert catalog["requirements"][0]["requirement_id"] == "round_clock"
    transaction, = catalog["requirements"][1:]
    assert transaction["design_context"]["source_index"] == 1
    assert len(sections["algorithm"]["specification"]["atomic_mutations"]) == 2


def test_engineering_constraints_are_not_content_driver_requirements() -> None:
    assert CONTENT_GRAPH_DRIVER_CONCERNS == (
        "assets",
        "interactions",
        "displayed_state",
    )
    assert set(CONTENT_GRAPH_DRIVER_CONCERNS).isdisjoint(
        CONTENT_GRAPH_HOST_CONSTRAINT_CONCERNS
    )


def test_engineering_resource_rows_are_host_content_constraints() -> None:
    assert {"paths", "registries", "data_resources"} <= set(
        CONTENT_GRAPH_HOST_CONSTRAINT_CONCERNS
    )


def _resource_section(concern: str, rows: list[dict]) -> dict:
    specification = {
        name: []
        for name in DETAIL_RECORDS["resources_and_ui"]
    }
    specification[concern] = rows
    specification["inapplicable_concerns"] = []
    return {
        "resources_and_ui": {
            "specification": specification,
            "constraint_evidence_refs": [],
        }
    }


def test_registry_constraint_requires_backend_even_without_synthetic_entity() -> None:
    structured = _resource_section(
        "registries",
        [{
            "purpose": "ore tags",
            "identifier": "space_mode_resources_ore_tags",
            "binding_requirement": "bind resource types without inventing content",
        }],
    )

    assert content_owned_refs(structured, {}) == frozenset()


def test_data_resource_requires_backend_even_without_synthetic_entity() -> None:
    structured = _resource_section(
        "data_resources",
        [{
            "kind": "tag",
            "purpose": "ore resource metadata",
            "owner": "space_mode",
        }],
    )

    assert content_owned_refs(structured, {}) == frozenset()


def test_host_constraints_are_preserved_without_driver_requirements() -> None:
    structured = _resource_section(
        "data_resources",
        [{
            "kind": "tag",
            "purpose": "ore resource metadata",
            "owner": "space_mode",
        }],
    )

    catalog = content_request_catalog(
        structured,
        requested_prompt="space mode",
    )

    assert catalog["requirements"] == []
    assert catalog["host_constraints"] == {
        "data_resources": [{
            "kind": "tag",
            "purpose": "ore resource metadata",
            "owner": "space_mode",
        }]
    }


def test_host_constraints_do_not_become_content_requirements() -> None:
    specification = {
        name: []
        for name in DETAIL_RECORDS["resources_and_ui"]
    }
    specification["assets"] = [{
        "kind": "item",
        "purpose": "moon ore icon",
        "production_owner": "resource_asset_production",
    }]
    specification["data_resources"] = [{
        "kind": "tag",
        "purpose": "ore grouping",
        "owner": "moon_ore",
    }]
    specification["registries"] = [{
        "purpose": "register moon ore",
        "identifier": "moon_ore_registry",
        "binding_requirement": "bind existing content",
    }]
    specification["inapplicable_concerns"] = []
    structured = {
        "resources_and_ui": {
            "specification": specification,
            "constraint_evidence_refs": [],
        }
    }

    catalog = content_request_catalog(
        structured,
        requested_prompt="moon ore",
    )

    assert [row["coverage_ref"] for row in catalog["requirements"]] == [
        "resources_and_ui.assets",
    ]
    assert set(catalog["host_constraints"]) == {
        "data_resources",
        "registries",
    }


def test_host_constraint_cannot_be_smuggled_as_content_requirement() -> None:
    catalog = {
        "requirements": [{
            "requirement_id": "content_data_resources_forbidden",
            "statement": "engineering data resource",
            "coverage_ref": "resources_and_ui.data_resources",
        }],
        "host_constraints": {},
    }

    with pytest.raises(
        SlotFillError,
        match="CONTENT_HOST_CONSTRAINT_AS_REQUIREMENT",
    ):
        compile_content_graph(
            "test",
            object(),
            request_catalog=catalog,
        )


@pytest.mark.parametrize("concern", (
    "assets", "interactions", "displayed_state",
))
def test_canonical_content_obligation_is_not_a_requirement_to_create_new_entity(concern):
    from minecraft_mod_ai.authored_content_contract import (
        CONTENT_CONCERN_MINIMUM_ENTITY_COUNT,
    )
    fields = DETAIL_RECORDS["resources_and_ui"][concern].split()
    sample = {field: "user-owned value" for field in fields}
    structured = _resource_section(concern, [sample])
    catalog = content_request_catalog(
        structured, requested_prompt="An arbitrary gameplay request",
    )
    owner = next(row for row in catalog["requirements"]
                 if row.get("coverage_ref") == f"resources_and_ui.{concern}")
    assert owner["minimum_entity_count"] == 0
    assert owner["source_records"] == [sample]
    assert CONTENT_CONCERN_MINIMUM_ENTITY_COUNT[concern] == 0
    # Discovery is not implementation. Without backend fact proofs, this
    # concern must remain uncovered for Typed PlanIR rather than waived.
    assert f"resources_and_ui.{concern}" not in content_owned_refs(
        structured,
        {"_content_requirements": [{
            "coverage_ref": f"resources_and_ui.{concern}",
            "source_records": [sample],
            "requirement_id": owner["requirement_id"],
        }], "modules": [], "_content_entities": [], "_implementation_facts": []},
    )


@pytest.mark.parametrize("concern,content_kind", [
    ("interactions", "gui"),
    ("interactions", "item"),
    ("displayed_state", "gui"),
])
def test_passive_content_cannot_fake_runtime_implementation_coverage(
    concern, content_kind,
):
    from minecraft_mod_ai.content_design_contract import CONTENT_KIND_TO_FACT_TYPE
    structured = _resource_section(
        concern,
        [{field: "source-owned" for field in
          DETAIL_RECORDS["resources_and_ui"][concern].split()}],
    )
    catalog = content_request_catalog(
        structured, requested_prompt="An independent runtime behavior",
    )
    requirement = next(row for row in catalog["requirements"]
                       if row.get("coverage_ref") == f"resources_and_ui.{concern}")
    id_ = "existing_semantic_owner"
    design = {
        "_content_requirements": [{
            "requirement_id": requirement["requirement_id"],
            "coverage_ref": requirement["coverage_ref"],
            "source_records": requirement["source_records"],
        }],
        "_content_entities": [{
            "entity_id": id_, "kind": content_kind,
            "requirement_refs": [requirement["requirement_id"]],
        }],
        "modules": [{"module_id": id_}],
        "_implementation_facts": [{
            "subject": id_,
            "fact_type": CONTENT_KIND_TO_FACT_TYPE[content_kind].value,
        }],
    }
    assert f"resources_and_ui.{concern}" not in content_owned_refs(
        structured, design,
    )


def test_legacy_content_facts_without_binding_ledger_do_not_claim_every_concern():
    structured = _resource_section(
        "interactions",
        [{field: "source" for field in
          DETAIL_RECORDS["resources_and_ui"]["interactions"].split()}],
    )
    assert "resources_and_ui.interactions" not in content_owned_refs(
        structured, {"_implementation_facts": [
            {"subject": "irrelevant", "fact_type": "item_exists"},
        ]},
    )


def test_executable_content_owner_can_cover_interaction_without_gui_shortcut():
    from minecraft_mod_ai.content_design_contract import CONTENT_KIND_TO_FACT_TYPE
    kind = "custom_item_behavior"
    structured = _resource_section(
        "interactions",
        [{field: "original requirement" for field in
          DETAIL_RECORDS["resources_and_ui"]["interactions"].split()}],
    )
    catalog = content_request_catalog(
        structured, requested_prompt="A user-defined runtime action",
    )
    owner = next(row for row in catalog["requirements"]
                 if row.get("coverage_ref") == "resources_and_ui.interactions")
    entity_id = "verified_interaction_owner"
    design = {
        "_content_requirements": [{
            "requirement_id": owner["requirement_id"],
            "coverage_ref": owner["coverage_ref"],
            "source_records": owner["source_records"],
        }],
        "_content_entities": [{
            "entity_id": entity_id, "kind": kind,
            "requirement_refs": [owner["requirement_id"]],
        }],
        "modules": [{"module_id": entity_id}],
        "_implementation_facts": [{
            "subject": entity_id,
            "fact_type": CONTENT_KIND_TO_FACT_TYPE[kind].value,
        }],
    }
    assert "resources_and_ui.interactions" in content_owned_refs(
        structured, design,
    )


def test_runtime_ui_concerns_have_separate_typed_platform_owners():
    from minecraft_mod_ai.typed_platform_ir import platform_coverable_refs
    assert platform_coverable_refs(
        "gui", ["resources_and_ui.interactions",
                "resources_and_ui.displayed_state"],
    ) == ("resources_and_ui.interactions",
          "resources_and_ui.displayed_state")


def test_only_file_path_placement_is_automatically_host_covered():
    from minecraft_mod_ai.typed_platform_ir import platform_coverable_refs
    source = _resource_section(
        "paths",
        [{field: "source path requirement" for field in
          DETAIL_RECORDS["resources_and_ui"]["paths"].split()}],
    )
    assert content_owned_refs(source, {}) == frozenset({
        "resources_and_ui.paths"
    })
    # Registry/data-resource implementation is a real backend obligation.
    assert "resources_and_ui.registries" in platform_coverable_refs(
        "item", ["resources_and_ui.registries"],
    )
    assert "resources_and_ui.data_resources" in platform_coverable_refs(
        "item", ["resources_and_ui.data_resources"],
    )


def test_registry_or_data_rows_cannot_be_waived_by_unrelated_content_facts():
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
    specification = {
        name: [] for name in DETAIL_RECORDS["resources_and_ui"]
    }
    for concern in ("registries", "data_resources"):
        specification[concern] = [
            {key: "authored requirement"
             for key in DETAIL_RECORDS["resources_and_ui"][concern].split()}
        ]
    specification["inapplicable_concerns"] = []
    structured = {
        "resources_and_ui": {
            "specification": specification, "constraint_evidence_refs": [],
        }
    }
    assert content_owned_refs(
        structured,
        {"_implementation_facts": [
            {"fact_type": "item_exists", "subject": "irrelevant_item"}
        ], "_content_entities": [], "modules": []},
    ) == frozenset()


def test_all_materialized_data_resource_rows_require_distinct_matching_facts():
    from minecraft_mod_ai.content_design_contract import CONTENT_KIND_TO_FACT_TYPE

    rows = [
        {"kind": "tag", "purpose": "tag-one", "owner": "runtime"},
        {"kind": "crafting recipe", "purpose": "recipe-two", "owner": "runtime"},
    ]
    structured = _resource_section("data_resources", rows)
    def evidence(include_second=True):
        import hashlib
        import json
        rid = "content-data-resource-req"
        entries = [
            (0, "registry_tag", "tag-one", "tag_1"),
            (1, "crafting_recipe", "recipe-two", "recipe_2"),
        ]
        if not include_second:
            entries = entries[:1]
        return {
            "_content_requirements": [{
                "requirement_id": rid,
                "coverage_ref": "resources_and_ui.data_resources",
                "source_records": rows,
            }],
            "_content_entities": [{
                "kind": kind, "role": role, "entity_id": ident,
                "requirement_refs": [rid],
                "host_derived_resource_definition": True,
                "source_resource_record_index": index,
                "source_resource_record_sha256": hashlib.sha256(
                    json.dumps(rows[index], ensure_ascii=False,
                               sort_keys=True, separators=(",", ":"),
                               default=str).encode("utf-8")
                ).hexdigest(),
            } for index, kind, role, ident in entries],
            "modules": [{
                "module_id": ident,
                "kind": "tag" if kind == "registry_tag" else "recipe",
                "config": {"requirement_refs": [rid]},
            } for _, kind, _, ident in entries],
            "_implementation_facts": [{
                "fact_id": ident + ".resource",
                "subject": ident,
                "fact_type": CONTENT_KIND_TO_FACT_TYPE[kind].value,
                "parent_requirement": rid,
                "value": ({"registry_kind": "item", "members": ["test:ore"]}
                          if kind == "registry_tag" else {"kind": "shapeless", "count": 1,
                          "ingredients": ["test:ore"], "result_id": "test:ingot"}),
            } for _, kind, _, ident in entries],
        }
    assert "resources_and_ui.data_resources" in content_owned_refs(
        structured, evidence(),
    )
    assert "resources_and_ui.data_resources" not in content_owned_refs(
        structured, evidence(include_second=False),
    )
    stale = evidence()
    stale["_content_entities"][0]["source_resource_record_sha256"] = "0" * 64
    assert "resources_and_ui.data_resources" not in content_owned_refs(
        structured, stale,
    )
    foreign = evidence()
    foreign["_content_entities"][0]["requirement_refs"] = ["other-requirement"]
    assert "resources_and_ui.data_resources" not in content_owned_refs(
        structured, foreign,
    )
    reordered = evidence()
    reordered["_content_entities"][0]["source_resource_record_index"] = 1
    assert "resources_and_ui.data_resources" not in content_owned_refs(
        structured, reordered,
    )
    invalid = evidence()
    invalid["_implementation_facts"][0]["value"]["members"] = []
    assert "resources_and_ui.data_resources" not in content_owned_refs(structured, invalid)


def test_duplicate_data_resource_requests_cannot_share_one_resource_fact():
    from minecraft_mod_ai.content_design_contract import CONTENT_KIND_TO_FACT_TYPE

    rows = [
        {"kind": "tag", "purpose": "shared-purpose", "owner": "runtime"},
        {"kind": "tag", "purpose": "shared-purpose", "owner": "runtime"},
    ]
    structured = _resource_section("data_resources", rows)
    data = {
        "_content_entities": [{
            "kind": "registry_tag", "role": "shared-purpose",
            "entity_id": "one", "host_derived_resource_definition": True,
        }],
        "modules": [{"module_id": "one"}],
        "_implementation_facts": [{
            "subject": "one",
            "fact_type": CONTENT_KIND_TO_FACT_TYPE["registry_tag"].value,
        }],
    }
    assert "resources_and_ui.data_resources" not in content_owned_refs(
        structured, data,
    )


def test_request_scope_preserves_gameplay_steps_and_entry_points_as_independent_work():
    """A coarse feature is not a substitute for its executable action graph."""
    algorithm = {name: [] for name in DETAIL_RECORDS["algorithm"]}
    algorithm["inapplicable_concerns"] = []
    algorithm["steps"] = [
        {"operation": "place_plant", "source_requirement_id": "farming",
         "input": "seed and plot", "output": "placed crop", "next_step": "grow"},
        {"operation": "grow", "source_requirement_id": "farming",
         "input": "placed crop", "output": "harvestable block", "next_step": "harvest"},
        {"operation": "harvest", "source_requirement_id": "farming",
         "input": "ripe crop", "output": "inventory crop", "next_step": "cook"},
    ]
    algorithm["atomic_mutations"] = [
        {"mutations": "Deduct ingredient and deliver meal",
         "commit": "Give the meal", "rollback": "Restore ingredient",
         "source_requirement_id": "cooking"},
        {"mutations": "Change an unrelated vault balance",
         "commit": "Commit new balance", "rollback": "Restore vault balance"},
    ]
    integration = {name: [] for name in DETAIL_RECORDS["integration"]}
    integration["inapplicable_concerns"] = []
    integration["entry_points"] = [
        {"boundary": "server_gameplay", "owner": "world",
         "trigger": "crop_tick", "source_requirement_id": "farming"},
        {"boundary": "server_gameplay", "owner": "player",
         "trigger": "cooking_action", "source_requirement_id": "cooking"},
    ]
    sections = {
        "algorithm": {"specification": algorithm, "constraint_evidence_refs": []},
        "integration": {"specification": integration, "constraint_evidence_refs": []},
    }
    scope = {"requirements": [
        {"requirement_id": "farming", "statement": "Grow and harvest crops",
         "implementation_role": "gameplay"},
        {"requirement_id": "cooking", "statement": "Cook harvested crops",
         "implementation_role": "gameplay"},
    ]}
    catalog = content_request_catalog(
        sections, requested_prompt="Implement a playable agricultural world",
        request_scope=scope,
    )
    rows = catalog["requirements"]
    # Request scope stays first, preserving the original independent obligations.
    assert [row["requirement_id"] for row in rows[:2]] == ["farming", "cooking"]
    work = [
        (row["design_context"].get("source_section"),
         row["design_context"].get("source_concern"),
         row["design_context"].get("source_index"))
        for row in rows[2:]
    ]
    assert work == [
        ("integration", "entry_points", 0),
        ("integration", "entry_points", 1),
        ("algorithm", "steps", 0),
        ("algorithm", "steps", 1),
        ("algorithm", "steps", 2),
        ("algorithm", "atomic_mutations", 1),
    ]
    # Source-runtime owns the cooking transaction; it must not be duplicated
    # by the content graph, unlike independent integration and step owners.
    assert not any(
        row["design_context"].get("source_section") == "algorithm"
        and row["design_context"].get("source_concern") == "atomic_mutations"
        and row["design_context"].get("source_index") == 0
        for row in rows
    )
    assert all(row["design_context"]["gameplay_record"] for row in rows[2:])


def test_actionable_work_survives_request_scope_without_atomic_mutations():
    algorithm = {name: [] for name in DETAIL_RECORDS["algorithm"]}
    algorithm["inapplicable_concerns"] = []
    algorithm["steps"] = [{"operation": "open_the_gate", "input": "interaction", "output": "open", "next_step": "enter"}]
    sections = {"algorithm": {"specification": algorithm, "constraint_evidence_refs": []}}
    rows = content_request_catalog(
        sections, requested_prompt="Make a playable door",
        request_scope={"requirements": [
            {"requirement_id": "doors", "statement": "Open a gate",
             "implementation_role": "gameplay"},
        ]},
    )["requirements"]
    assert len(rows) == 2
    assert rows[0]["requirement_id"] == "doors"
    assert rows[1]["design_context"]["source_concern"] == "steps"


def test_entrypoint_interaction_requires_exact_runtime_owner_and_material_identity():
    from dataclasses import replace
    from types import SimpleNamespace

    from minecraft_mod_ai.authored_production import _route_saved_interactions
    from minecraft_mod_ai.implementation_fact import ImplementationFact
    from minecraft_mod_ai.prompt_fact_types import FactType

    integration = {name: [] for name in DETAIL_RECORDS["integration"]}
    integration["inapplicable_concerns"] = []
    integration["entry_points"] = [{"boundary": "panel", "trigger": "activate",
                                    "owner": "controls", "source_requirement_id": "switch"}]
    sections = {"integration": {"specification": integration, "constraint_evidence_refs": []}}
    scope = {"requirements": [{"requirement_id": "switch", "statement": "Activate the panel"}]}
    plan = SimpleNamespace(request_scope=scope, structured_sections=sections, requested_prompt="panel",
                           content_design={"_request_runtime_owners": [{
                               "feature_id": "switch", "owner_module": "controls",
                               "worksheet_record_refs": ["integration.entry_points[0]"]}]})
    _, entry = content_request_catalog(sections, requested_prompt="panel", request_scope=scope)["requirements"]
    base = ImplementationFact("panel.exists", FactType.ITEM_EXISTS, "panel")
    interaction = replace(base, fact_id="panel.action", fact_type=FactType.CUSTOM_ITEM_BEHAVIOR,
                          parent_requirement=entry["requirement_id"], source_clause=entry["statement"])
    separate = replace(interaction, fact_id="other.action", source_clause="Separate item interaction")
    assert _route_saved_interactions(plan, (), (base, interaction, separate))[1] == (base, separate)
    assert _route_saved_interactions(plan, (), (interaction,))[1] == (interaction,)
    plan.content_design["_request_runtime_owners"][0]["worksheet_record_refs"] = ["integration.entry_points[1]"]
    assert _route_saved_interactions(plan, (), (base, interaction))[1] == (base, interaction)



def test_request_feature_discovery_schema_excludes_action_only_identities(monkeypatch):
    from minecraft_mod_ai import content_design_graph as graph
    from minecraft_mod_ai.design_generation_schema import context_bound_record_schema
    from minecraft_mod_ai.task_template_catalog import load_record_template

    scope = {"requirements": [{"requirement_id": "a", "statement": "Use a tool",
                               "implementation_role": "gameplay"}]}
    catalog = content_request_catalog({}, requested_prompt="Use a tool", request_scope=scope)
    assert catalog["host_constraints"]["content_identity_policy"] == "material_and_runtime_separate_v1"

    class StopAfterSchema(Exception):
        pass

    def check(records, context):
        schema = context_bound_record_schema("design/content_entity",
            load_record_template("design/content_entity")["record_schema"], context)
        allowed = schema["properties"]["kind"]["enum"]
        assert "block" in allowed and "item" in allowed
        assert "custom_block_behavior" not in allowed
        assert "custom_item_behavior" not in allowed
        raise StopAfterSchema

    monkeypatch.setattr(graph, "_author_content_entity_records", check)
    with pytest.raises(StopAfterSchema):
        graph.compile_content_graph("Use a tool", object(), request_catalog=catalog)
