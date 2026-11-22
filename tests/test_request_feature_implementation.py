from __future__ import annotations

from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.content_design_graph import compile_content_graph


def test_zero_entity_feature_remains_executable_work(monkeypatch):
    monkeypatch.setattr("minecraft_mod_ai.content_design_graph.run_record_template",
                        lambda *args, **kwargs: {"records": []})
    row = {"requirement_id": "request_planet", "statement": "Travel to planets",
           "design_context": {"source_section": "request_scope", "source_concern": "features",
                              "source_feature": {"implementation_role": "gameplay"}}}
    result = compile_content_graph("Travel to planets", object(),
                                   request_catalog={"requirements": [row], "host_constraints": {}})
    assert result["modules"] == []
    assert result["_request_requirements"][0]["requirement_id"] == "request_planet"
    assert result["_residual_request_features"][0]["statement"] == "Travel to planets"


def test_feature_glue_uses_registered_java_and_real_fabric_startup():
    from minecraft_mod_ai.artifact_job import (
        canonical_main_entrypoints,
        validate_artifact_job_graph,
    )
    from minecraft_mod_ai.authored_feature_implementation import (
        compile_request_feature_jobs,
    )
    from minecraft_mod_ai.host_version_catalog import host_target

    adapter = host_target("26.1.2")
    plan = AuthoredPlan("Travel to planets", "Saved worksheet", request_scope={
        "requirements": [{
            "requirement_id": "request_planet", "statement": "Travel to planets",
            "search_query": "space travel", "implementation_role": "gameplay",
        }],
        "behavior_requirements": [{
            "behavior_id": "behavior_travel", "requirement_id": "request_planet",
            "intent": "Travel to planets", "source_quote": "Travel to planets",
            "trigger": "Requested journey", "effects": "Arrive at a planet",
            "state_reads": [], "state_writes": [],
        }],
    })
    modules, jobs = compile_request_feature_jobs(
        plan, adapter=adapter, mod_id="space", package_name="test.space",
        content_modules=(), content_jobs=(),
    )
    assert modules[0].kind == "integration"
    assert modules[0].config["requirement_refs"] == ["request_planet"]
    assert jobs[0].canonical_leaf == "minecraft/event/callback"
    validate_artifact_job_graph(jobs, module_ids=[m.module_id for m in modules])
    entrypoints = canonical_main_entrypoints(jobs)
    spec = jobs[0].deterministic_inputs["_canonical_inputs"]["event_callback_input"]
    assert entrypoints == (spec["bindings"]["package_name"] + "." + spec["bindings"]["class_name"],)
    assert "onInitialize" in spec["output_schema"]["pattern"]
    assert "Travel to planets" in spec["requirement"]
    assert "player_join" not in spec["bindings"]
    from minecraft_mod_ai.integrity_bootstrap import get_integrity_authority
    get_integrity_authority().types.validate_input(
        "minecraft/event/callback:input", jobs[0].deterministic_inputs["_canonical_inputs"],
    )
    import json

    from minecraft_mod_ai.canonical_generators import generate_canonical_leaf

    class Router:
        def generate_text(self, role, messages, **kwargs):
            assert role == "coder"
            assert "Travel to planets" in messages[-1]["content"]
            return json.dumps(
                f"package {spec['bindings']['package_name']}; "
                f"public final class {spec['bindings']['class_name']} implements net.fabricmc.api.ModInitializer "
                "{ public void onInitialize() { System.out.println(\"test startup\"); } }"
            )

    generated = generate_canonical_leaf(jobs[0].deterministic_inputs["_canonical_inputs"],
                                        leaf_id=jobs[0].canonical_leaf, router=Router(),
                                        authority=get_integrity_authority())
    assert "onInitialize" in generated["event_callback_artifact"]
    assert generated["event_callback_receipt"]["context_id"] == adapter.version_context.context_id


def test_explicit_gui_feature_uses_existing_screen_without_extra_server_class():
    from types import SimpleNamespace

    from minecraft_mod_ai.authored_feature_implementation import (
        compile_request_feature_jobs,
    )

    plan = AuthoredPlan("Shipyard screen", "Saved", request_scope={"requirements": [{
        "requirement_id": "screen", "statement": "Show shipyard screen", "implementation_role": "interface",
    }]})
    modules, jobs = compile_request_feature_jobs(
        plan, adapter=SimpleNamespace(), mod_id="space", package_name="test.space",
        content_modules=(SimpleNamespace(kind="gui", config={"requirement_refs": ["screen"]}),),
        content_jobs=(),
    )
    assert modules == jobs == ()


def test_non_executable_context_heading_does_not_spawn_fake_mod_initializer():
    from minecraft_mod_ai.authored_feature_implementation import compile_request_feature_jobs
    from minecraft_mod_ai.host_version_catalog import host_target

    plan = AuthoredPlan("Space mod with combat", "Saved", request_scope={
        "requirements": [
            {"requirement_id": "scope", "statement": "Space mod", "implementation_role": "gameplay"},
            {"requirement_id": "combat", "statement": "Fight a hostile creature",
             "implementation_role": "gameplay"},
        ],
        "behavior_requirements": [
            {"behavior_id": "scope_behavior", "requirement_id": "scope",
             "source_status": "source_preserved_unresolved",
             "intent": "Space mod", "source_quote": "Space mod", "effects": "Space mod",
             "trigger": "", "state_reads": [], "state_writes": []},
            {"behavior_id": "fight_behavior", "requirement_id": "combat",
             "source_status": "grounded", "intent": "Fight a hostile creature",
             "source_quote": "Fight a hostile creature",
             "trigger": "Player attacks a hostile creature",
             "effects": "The creature takes damage", "state_reads": [], "state_writes": []},
        ],
    })
    modules, jobs = compile_request_feature_jobs(
        plan, adapter=host_target("26.1.2"), mod_id="space", package_name="test.space",
        content_modules=(), content_jobs=(),
    )
    assert len(modules) == len(jobs) == 1
    assert modules[0].config["requirement_refs"] == ["combat"]
    assert all("scope" not in module.module_id for module in modules)
    # The context heading remains in request_scope; it is not a claimed
    # implemented callback or a disguised gameplay success.
    assert len(plan.request_scope["requirements"]) == 2


def test_only_unresolved_context_is_not_misreported_as_executable():
    import pytest

    from minecraft_mod_ai.authored_feature_implementation import compile_request_feature_jobs
    plan = AuthoredPlan("Space mod", "Saved", request_scope={
        "requirements": [{"requirement_id": "scope", "statement": "Space mod",
                          "implementation_role": "gameplay"}],
        "behavior_requirements": [
            {"behavior_id": "scope_behavior", "requirement_id": "scope",
             "source_status": "source_preserved_unresolved",
             "intent": "Space mod", "effects": "Space mod", "trigger": "",
             "state_reads": [], "state_writes": []},
        ],
    })
    with pytest.raises(ValueError, match="REQUEST_FEATURE_EXECUTABLE_BEHAVIOR_REQUIRED"):
        compile_request_feature_jobs(
            plan, adapter=object(), mod_id="space", package_name="test.space",
            content_modules=(), content_jobs=(),
        )


def test_feature_integration_receives_content_source_even_without_matching_requirement_refs():
    """Log 34: shipyard GUI existed, but request-specific feature saw no site."""
    import json
    from types import SimpleNamespace
    from minecraft_mod_ai.authored_feature_implementation import compile_request_feature_jobs
    from minecraft_mod_ai.complete_spec import ProductionModule
    from minecraft_mod_ai.host_version_catalog import host_target

    plan = AuthoredPlan("Modular spacecraft construction", "Saved", request_scope={
        "requirements": [{
            "requirement_id": "ship_builder",
            "statement": "Place ship sections into a spacecraft",
            "implementation_role": "gameplay",
        }],
        "behavior_requirements": [{
            "behavior_id": "build_section", "requirement_id": "ship_builder",
            "intent": "Build modular spacecraft", "source_quote": "Place ship sections",
            "trigger": "Player confirms ship section selection",
            "effects": "Builds selected section", "state_reads": [],
            "state_writes": [],
        }],
    })
    # Content authored before feature decomposition may preserve an unrelated
    # content entity ID and omit the request requirement_id association.
    gui = ProductionModule("shipyard_ui", "gui", {
        "requirement_refs": ["catalog_generated_shipyard"],
    })
    item = ProductionModule("spacecraft_parts", "item", {
        "requirement_refs": [],
    })
    gui.validate()
    item.validate()
    modules, jobs = compile_request_feature_jobs(
        plan, adapter=host_target("26.1.2"), mod_id="space",
        package_name="test.space",
        content_modules=(gui, item),
        content_jobs=(
            SimpleNamespace(
                owner_module=gui.module_id,
                target_path="src/main/java/test/space/ShipyardScreen.java",
                deterministic_inputs={}, canonical_leaf="",
                produces=("shipyard_ui.source_artifact",),
            ),
            SimpleNamespace(
                owner_module=item.module_id,
                target_path="src/main/java/test/space/SpacecraftPart.java",
                deterministic_inputs={}, canonical_leaf="",
                produces=("spacecraft_parts.source_artifact",),
            ),
        ),
    )
    assert set(modules[0].depends_on) == {"shipyard_ui", "spacecraft_parts"}
    # The actual executor uses job.requires; module.depends_on is insufficient.
    assert set(jobs[0].requires) == {
        "shipyard_ui.source_artifact", "spacecraft_parts.source_artifact",
    }
    spec = jobs[0].deterministic_inputs["_canonical_inputs"]["event_callback_input"]
    paths = json.loads(spec["bindings"]["content_dependency_paths_json"])
    required = json.loads(spec["bindings"]["required_content_source_paths_json"])
    assert "src/main/java/test/space/ShipyardScreen.java" in paths
    assert "src/main/java/test/space/SpacecraftPart.java" in paths
    assert set(required) == {
        "src/main/java/test/space/ShipyardScreen.java",
        "src/main/java/test/space/SpacecraftPart.java",
    }


def test_integration_source_dependencies_are_not_inferred_from_intent_text():
    from minecraft_mod_ai.complete_spec import ProductionModule
    from minecraft_mod_ai.authored_feature_implementation import compile_request_feature_jobs
    from minecraft_mod_ai.host_version_catalog import host_target

    plan = AuthoredPlan("Explore other dimensions", "Saved", request_scope={
        "requirements": [{
            "requirement_id": "explore",
            "statement": "Explore another dimension",
            "implementation_role": "gameplay",
        }],
        "behavior_requirements": [{
            "behavior_id": "travel", "requirement_id": "explore",
            "intent": "Travel", "source_quote": "Explore another dimension",
            "trigger": "Player enters the portal",
            "effects": "Player travels", "state_reads": [], "state_writes": [],
        }],
    })
    content = ProductionModule("unrelated_named_owner", "block", {
        "requirement_refs": ["different_requirement"],
    })
    modules, jobs = compile_request_feature_jobs(
        plan, adapter=host_target("26.1.2"), mod_id="mods",
        package_name="test.mod", content_modules=(content,), content_jobs=(),
    )
    assert "unrelated_named_owner" in modules[0].depends_on
    assert len(jobs) == 1


def test_canonical_python_generator_java_path_is_required_before_callback_author():
    import json
    from minecraft_mod_ai.artifact_expansion import expand_facts_to_jobs
    from minecraft_mod_ai.complete_spec import ProductionModule
    from minecraft_mod_ai.authored_feature_implementation import compile_request_feature_jobs
    from minecraft_mod_ai.host_version_catalog import host_target
    from minecraft_mod_ai.prompt_fact_types import FactType, PromptFact
    from minecraft_mod_ai.task_template_catalog import canonical_specification_input

    adapter = host_target("auto")
    jobs = expand_facts_to_jobs(
        [PromptFact(fact_id="entity_alien", fact_type=FactType.ENTITY_EXISTS,
                    subject="alien_hostile_entity")],
        mod_id="space", package_name="example.space",
        version_context=adapter.version_context,
    )
    entity = next(j for j in jobs if j.canonical_leaf == "minecraft/entity/type")
    assert not entity.target_path  # The real path is in canonical input.
    leaf_input = entity.deterministic_inputs["_canonical_inputs"]
    expected = canonical_specification_input(
        entity.canonical_leaf, leaf_input,
    )["target_path"]
    plan = AuthoredPlan("Fight alien", "Saved", request_scope={
        "requirements": [{"requirement_id": "battle", "statement": "Fight an alien",
                          "implementation_role": "gameplay"}],
        "behavior_requirements": [{
            "behavior_id": "fight_alien", "requirement_id": "battle",
            "intent": "Fight alien", "source_quote": "Fight an alien",
            "trigger": "Player attacks alien", "effects": "Alien loses health",
            "state_reads": [], "state_writes": [],
        }],
    })
    modules, produced = compile_request_feature_jobs(
        plan, adapter=adapter, mod_id="space", package_name="example.space",
        content_modules=(ProductionModule("alien_hostile_entity", "entity",
                                          {"requirement_refs": []}),),
        content_jobs=(entity,),
    )
    spec = produced[0].deterministic_inputs["_canonical_inputs"]["event_callback_input"]
    required = json.loads(spec["bindings"]["required_content_source_paths_json"])
    assert expected in required
    assert set(produced[0].requires) == set(entity.produces)


def test_feature_java_author_receives_original_source_steps_and_real_ui_abi():
    """Model-authored feature prose cannot erase its concrete execution graph."""
    import hashlib
    import json
    from types import SimpleNamespace
    from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS
    from minecraft_mod_ai.authored_feature_implementation import (
        _owned_source_execution_records,
    )
    from minecraft_mod_ai.construction_contract import construction_contract

    steps = {key: [] for key in DETAIL_RECORDS["algorithm"]}
    steps["inapplicable_concerns"] = []
    steps["steps"] = [
        {"operation": "grow", "input": "planted seed", "output": "mature crop",
         "next_step": "harvest", "source_requirement_id": "farming"},
        {"operation": "cook", "input": "harvested food", "output": "cooked meal",
         "next_step": "serve", "source_requirement_id": "cooking"},
    ]
    integration = {key: [] for key in DETAIL_RECORDS["integration"]}
    integration["inapplicable_concerns"] = []
    integration["entry_points"] = [
        {"boundary": "server", "owner": "world", "trigger": "random_tick",
         "source_requirement_id": "farming"},
    ]
    resources = {key: [] for key in DETAIL_RECORDS["resources_and_ui"]}
    resources["inapplicable_concerns"] = []
    resources["registries"] = [
        {"identifier": "farm_registry", "purpose": "crop registration",
         "binding_requirement": "materialized producer required",
         "source_requirement_id": "farming"},
    ]
    resources["data_resources"] = [
        {"kind": "registry", "purpose": "season to crop lookup",
         "owner": "world", "source_requirement_id": "farming"},
    ]
    resources["interactions"] = [
        {"trigger": "player selects a seed", "client_feedback": "show plant",
         "server_action": {"intent": "plant", "inputs": []},
         "source_requirement_id": "farming"},
        {"trigger": "player cooks food", "client_feedback": "show meal",
         "server_action": {"intent": "cook", "inputs": []},
         "source_requirement_id": "cooking"},
    ]
    plan = SimpleNamespace(structured_sections={
        "algorithm": {"specification": steps, "constraint_evidence_refs": []},
        "integration": {"specification": integration, "constraint_evidence_refs": []},
        "resources_and_ui": {"specification": resources, "constraint_evidence_refs": []},
    })
    records = _owned_source_execution_records(plan, "farming")
    assert [row["record_ref"] for row in records] == [
        "algorithm.steps[0]",
        "integration.entry_points[0]",
        "resources_and_ui.registries[0]",
        "resources_and_ui.data_resources[0]",
        "resources_and_ui.interactions[0]",
    ]
    assert all(row["source_requirement_id"] == "farming" for row in records)
    assert records[0]["record"]["operation"] == "grow"
    assert records[4]["record"]["server_action"]["inputs"] == []
    assert all(
        row["implementation_status"] == "source_owned_unverified"
        for row in records
    )
    for row in records:
        encoded = json.dumps(
            row["record"], ensure_ascii=False, sort_keys=True,
            separators=(",", ":"), allow_nan=False,
        ).encode("utf-8")
        assert row["source_sha256"] == hashlib.sha256(encoded).hexdigest()
    assert [row["record_ref"] for row in _owned_source_execution_records(plan, "cooking")] == [
        "algorithm.steps[1]", "resources_and_ui.interactions[1]",
    ]

    bindings = {"source_execution_records_json": json.dumps(records)}
    contract, pages = construction_contract(
        {"id": "minecraft/event/callback", "task": "real feature",
         "rules": [], "inputs": [], "host_requirements": {}},
        {}, {"bindings": bindings},
    )
    assert pages["source_execution_records_json"] == records
    assert contract["binding_pages"][0]["unit_count"] == 5


def test_passive_item_cannot_discharge_executable_request_feature(monkeypatch):
    """Original candidate JAR had many items but no growth/cooking runtime."""
    from minecraft_mod_ai import content_design_graph as graph

    def records(_router, identifier, *, context, **kwargs):
        if identifier == "design/content_entity":
            return {"records": [
                {"entity_id": "new_item", "kind": "item",
                 "role": "Registered item"}
            ]}
        if identifier == "design/content_property":
            return {"records": [
                {"property": "display_name", "value": "New Item"},
                {"property": "main_color", "value": "#88AA66"},
                {"property": "shape", "value": "flat"},
            ]}
        return {"records": []}

    monkeypatch.setattr(graph, "run_record_template", records)
    request = {
        "requirement_id": "request_gameplay",
        "requirement": "Implement the owned world interaction",
        "design_context": {
            "source_section": "request_scope",
            "source_concern": "features",
            "source_feature": {"implementation_role": "gameplay"},
        },
    }
    design = graph.compile_content_graph(
        "Implement a world interaction", object(),
        request_catalog={"requirements": [request], "host_constraints": {}},
        mod_id="example",
    )
    assert [row.kind for row in design["modules"]] == ["item"]
    assert [row["requirement_id"] for row in design["_residual_request_features"]] == [
        "request_gameplay",
    ]


def test_content_only_request_can_still_be_owned_by_registered_content(monkeypatch):
    from minecraft_mod_ai import content_design_graph as graph

    def records(_router, identifier, *, context, **kwargs):
        if identifier == "design/content_entity":
            return {"records": [{
                "entity_id": "new_item", "kind": "item", "role": "Registered item",
            }]}
        if identifier == "design/content_property":
            return {"records": [
                {"property": "display_name", "value": "New Item"},
                {"property": "main_color", "value": "#88AA66"},
                {"property": "shape", "value": "flat"},
            ]}
        return {"records": []}

    monkeypatch.setattr(graph, "run_record_template", records)
    request = {
        "requirement_id": "request_visual",
        "requirement": "Register a new visual item",
        "design_context": {
            "source_section": "request_scope",
            "source_concern": "features",
            "source_feature": {"implementation_role": "content"},
        },
    }
    design = graph.compile_content_graph(
        "Register a new item", object(),
        request_catalog={"requirements": [request], "host_constraints": {}},
        mod_id="example",
    )
    assert [row.kind for row in design["modules"]] == ["item"]
    assert design["_residual_request_features"] == []
