import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.complete_planner import CompleteGameDesignPlanner
from minecraft_mod_ai.host_version_catalog import host_target
from minecraft_mod_ai.planning_detail_slots import DETAIL_RECORDS


def _plan(*, extra_asset=None):
    prompt = "Track the pressure of a water tank and show its level to the player."
    statement = "Update the tank pressure and display its current reading."
    rid = "request_" + hashlib.sha256(f"{prompt}\0{0}\0{len(prompt)}\0{statement}".encode()).hexdigest()[:16]
    records = {concern: [] for concern in DETAIL_RECORDS["resources_and_ui"]}
    records.update({
        "assets": [{"kind": "registry", "purpose": "Tank definition table", "production_owner": "tank"}],
        "data_resources": [{"kind": "pressure_registry", "purpose": "Tank capacities", "owner": "tank"}],
        "displayed_state": [{"state": "The tank's current pressure", "authority": "server tank",
                             "synchronization": "refresh after the pressure changes"}],
        "registries": [{"identifier": "tank_table", "purpose": "Tank definitions",
                        "binding_requirement": "resolve tanks by identity"}],
    })
    for rows in records.values():
        for row in rows:
            row["source_requirement_id"] = rid
    records["inapplicable_concerns"] = []
    if extra_asset is not None:
        records["assets"].append({**extra_asset, "source_requirement_id": rid})
    return AuthoredPlan(prompt, "Saved", structured_sections={"resources_and_ui": {
        "specification": records, "constraint_evidence_refs": [],
    }}, request_scope={
        "requirements": [{"requirement_id": rid, "statement": statement, "implementation_role": "gameplay",
                          "source_span": {"text": prompt, "start": 0, "end": len(prompt)}}],
        "behavior_requirements": [{"behavior_id": "pressure_update", "requirement_id": rid,
                                   "intent": statement, "source_quote": prompt,
                                   "trigger": "Player changes a tank valve", "effects": statement,
                                   "state_reads": [], "state_writes": []}],
    })


@pytest.mark.parametrize("unconstrained_kind", [
    "pressure_registry",
    "registry + authored UI contract",
    "사용자 정의 데이터와 UI 복합 구조",
])
def test_bound_candidate_projects_all_owned_resource_rows_into_production(
    monkeypatch, tmp_path, unconstrained_kind,
):
    from minecraft_mod_ai.artifact_job import canonical_client_entrypoints, parse_artifact_jobs, validate_artifact_job_graph
    from minecraft_mod_ai.platform_resolver import PlatformSelection
    from minecraft_mod_ai.task_template_catalog import canonical_specification_input

    def content_discovery(*_args, request_catalog, **_kwargs):
        # An assigned source glue job is NOT a content materialization receipt.
        # Keep independently owned asset and UI discovery, with the original
        # feature also present; a zero-identity result remains permissible.
        requirements = request_catalog["requirements"]
        assert len(requirements) == 3
        assert sum(item["requirement_id"].startswith("request_")
                   for item in requirements) == 1
        by_concern = {item["coverage_ref"]: item for item in requirements
                      if "coverage_ref" in item}
        assert set(by_concern) == {
            "resources_and_ui.assets", "resources_and_ui.displayed_state",
        }
        assert by_concern["resources_and_ui.assets"]["source_records"][0]["kind"] == "registry"
        assert by_concern["resources_and_ui.displayed_state"]["source_records"][0]["state"]
        constraints = request_catalog["host_constraints"]
        assert set(constraints) == {"data_resources", "registries", "content_identity_policy"}
        assert constraints["content_identity_policy"] == "material_and_runtime_separate_v1"
        return {"modules": [], "assets": [], "_implementation_facts": []}

    monkeypatch.setattr("minecraft_mod_ai.content_design_graph.compile_content_graph", content_discovery)
    monkeypatch.setattr("minecraft_mod_ai.platform_target_research.target_research_callback",
                        lambda _brief: lambda _target: {})
    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_DIR", str(tmp_path))
    adapter = host_target("26.2")
    router = SimpleNamespace(_mmm_target_adapter=adapter, _mmm_production_platform_selection=PlatformSelection(
        adapter, "pinned", "test locked target", explicit_version=True, explicit_loader=True,
    ))
    authored = _plan()
    authored.structured_sections["resources_and_ui"]["specification"][
        "data_resources"][0]["kind"] = unconstrained_kind
    proposal = CompleteGameDesignPlanner(router).compile_for_production(authored)
    jobs = parse_artifact_jobs(proposal.game_design["_artifact_jobs"])
    validate_artifact_job_graph(jobs, module_ids=[module.module_id for module in proposal.modules])
    assert len(canonical_client_entrypoints(jobs)) == 1
    assert jobs[0].produces and set(jobs[1].requires) == set(jobs[0].produces)
    assert proposal.base_proposal.spec.platform.deterministic_module_kinds == ()
    manifest = proposal.game_design["_authored_execution_manifest"]
    assert [unit["job_id"] for unit in manifest["request_feature_units"]] == [job.job_id for job in jobs]

    # Legacy lowering also required the client output in the common callback.
    # Loading its sealed design should reproduce the fresh graph exactly.
    from copy import deepcopy
    from minecraft_mod_ai.production_result_recovery import rebuild_incompatible_java_graph
    stale_design = deepcopy(proposal.game_design)
    common_job, client_job = parse_artifact_jobs(stale_design["_artifact_jobs"])
    common_spec = canonical_specification_input(
        common_job.canonical_leaf, common_job.deterministic_inputs["_canonical_inputs"])
    client_spec = canonical_specification_input(
        client_job.canonical_leaf, client_job.deterministic_inputs["_canonical_inputs"])
    common_spec["bindings"]["required_content_source_paths_json"] = json.dumps([client_spec["target_path"]])
    stale_design["_artifact_jobs"][0] = common_job.to_dict()
    stale = replace(proposal, game_design=stale_design).with_hash()
    rebuilt = rebuild_incompatible_java_graph(stale)
    assert rebuilt.calculate_hash() == proposal.calculate_hash() != stale.calculate_hash()
    assert rebuild_incompatible_java_graph(rebuilt) is rebuilt

    from minecraft_mod_ai.final_artifact import build_authored_design_coverage_receipt

    coverage = build_authored_design_coverage_receipt(
        proposal_hash=proposal.calculate_hash(), requested_prompt=proposal.requested_prompt,
        authored_plan=proposal.game_design["authored_plan"], authored_manifest=manifest,
        module_ids=[module.module_id for module in proposal.modules],
        artifact_jobs=proposal.game_design["_artifact_jobs"], artifact_sha256="a" * 64,
        source_validation=None, build_report=None, jar_validation=None,
        gametest_passed=False, unresolved_gates=("target_compile",),
    )
    assert coverage["status"] != "PASS"
    assert coverage["verification"]["authored_design_binding"], coverage["findings"]

    records = {}
    for job in jobs:
        spec = canonical_specification_input(job.canonical_leaf, job.deterministic_inputs["_canonical_inputs"])
        for row in json.loads(spec["bindings"].get("source_platform_records_json", "[]")):
            records[row["record_ref"]] = (spec["side"], row["record"])
        if spec["side"] == "CLIENT":
            assert spec["target_path"].startswith("src/client/java/")
            assert "host_screen_capability" not in spec["bindings"]
            assert spec["slots"]
    assert len(jobs) == 2
    expected = authored.structured_sections["resources_and_ui"]["specification"]
    assert records == {
        f"resources_and_ui.{concern}[0]": (side, expected[concern][0])
        for concern, side in (("assets", "COMMON"), ("data_resources", "COMMON"),
                              ("registries", "COMMON"), ("displayed_state", "CLIENT"))
    }


def test_real_texture_without_producer_is_not_covered_by_common_source(monkeypatch, tmp_path):
    from minecraft_mod_ai.complete_spec import ProductionModule
    from minecraft_mod_ai.implementation_fact import FactType, ImplementationFact

    def content_discovery(*_args, request_catalog, **_kwargs):
        owner = next(row for row in request_catalog["requirements"]
                     if row.get("coverage_ref") == "resources_and_ui.assets")
        rid = owner["requirement_id"]
        return {"modules": [ProductionModule("unrelated_item", "item", {})], "assets": [],
                "_content_requirements": [owner], "_content_entities": [{
                    "entity_id": "unrelated_item", "kind": "item", "requirement_refs": [rid],
                }], "_implementation_facts": [ImplementationFact(
                    "item.exists", FactType.ITEM_EXISTS, "unrelated_item", parent_requirement=rid,
                )]}

    monkeypatch.setattr("minecraft_mod_ai.content_design_graph.compile_content_graph", content_discovery)
    monkeypatch.setenv("MMM_PLAN_CHECKPOINT_DIR", str(tmp_path))
    planner = CompleteGameDesignPlanner(None, adapter=host_target("26.2"), deterministic_module_kinds=())
    with pytest.raises(ValueError, match=r"SOURCE_RESOURCE_ASSET_PRODUCER_UNAVAILABLE.*resources_and_ui.assets"):
        planner._author_for_production(_plan(extra_asset={
            "kind": "texture", "purpose": "A 32px pressure dial", "production_owner": "tank",
        }))


def test_data_concern_combines_source_job_with_an_exact_artifact_fact():
    from minecraft_mod_ai.authored_content_contract import data_resource_source_json
    from minecraft_mod_ai.source_platform_work import fully_routed_source_platform_refs, source_platform_work

    plan = _plan()
    rid = plan.request_scope["requirements"][0]["requirement_id"]
    tag = {"kind": "tag", "purpose": "Pressure valve ingredients", "owner": "tank", "source_requirement_id": rid}
    plan.structured_sections["resources_and_ui"]["specification"]["data_resources"].append(tag)
    subject = "valve_materials"
    fact = {"fact_id": "valve_materials.resource", "fact_type": "REGISTRY_TAG", "subject": subject,
            "value": {"registry_kind": "item", "members": ["minecraft:copper_ingot"]},
            "provenance": "design", "parent_requirement": rid, "source_clause": data_resource_source_json(tag)}
    plan = replace(plan, content_design={
        "_mod_id": "tankdemo", "_implementation_facts": [fact],
        "modules": [{"module_id": subject, "kind": "tag", "config": {"requirement_refs": [rid]}}],
        "_content_entities": [{"entity_id": subject, "kind": "registry_tag", "role": tag["purpose"],
                               "requirement_refs": [rid], "host_derived_resource_definition": True,
                               "source_resource_record_index": 1, "source_resource_record_sha256":
                               hashlib.sha256(data_resource_source_json(tag).encode()).hexdigest()}],
    })
    work = source_platform_work(plan, host_target("26.2"))
    assert [row.record_ref for row in work if row.concern_ref.endswith("data_resources")] == ["resources_and_ui.data_resources[0]"]
    assert "resources_and_ui.data_resources" in fully_routed_source_platform_refs(plan, work)
    stored = plan.content_design["_implementation_facts"][0]
    stored["source_clause"] = "Different approved data definition"
    assert "resources_and_ui.data_resources" not in fully_routed_source_platform_refs(plan, work)
    stored["source_clause"] = data_resource_source_json(tag)
    stored["value"]["members"] = []
    assert "resources_and_ui.data_resources" not in fully_routed_source_platform_refs(plan, work)
    # All records implemented as genuine resource facts need no Java jobs.
    # A valid empty source-work set must not discard their proof.
    stored["value"]["members"] = ["minecraft:copper_ingot"]
    plan.structured_sections["resources_and_ui"]["specification"]["data_resources"] = [tag]
    plan.content_design["_content_entities"][0]["source_resource_record_index"] = 0
    assert "resources_and_ui.data_resources" in fully_routed_source_platform_refs(plan, ())
    stored["source_clause"] = "corrupted"
    assert "resources_and_ui.data_resources" not in fully_routed_source_platform_refs(plan, ())


def test_presentation_candidate_requires_live_rendered_value():
    from minecraft_mod_ai.canonical_java_target_contract import assert_canonical_java_target

    spec = {"side": "CLIENT", "leaf_id": "minecraft/screen/registration",
            "target_path": "src/client/java/test/Tank.java", "bindings": {
                "minecraft_version": "26.2", "source_presentation_entrypoint": "test.Tank",
                "source_platform_records_json": json.dumps([
                    {"record_ref": "resources_and_ui.displayed_state[0]", "record": {"state": "pressure"}},
                ]),
            }}
    source = """package test;
public final class Tank implements ClientModInitializer {
    public void onInitializeClient() { registerTankScreen(); }
    private void registerTankScreen() { UiRegistry.register(() -> new View()); }
    private static int fixedPressure() { return 0; }
    private static final class View extends Screen {
        public void extractRenderState(GuiGraphicsExtractor graphics, int x, int y, float d) {
            var label = Component.literal("Pressure: " + Snapshot.pressure());
            graphics.text(font, label, 2, 2, -1, false);
        }
    }
}
"""
    assert_canonical_java_target(source, spec)
    for expression in ('"0"', "fixedPressure()"):
        with pytest.raises(ValueError, match="SOURCE_PRESENTATION_LIVE_VALUE_REQUIRED"):
            assert_canonical_java_target(source.replace("Snapshot.pressure()", expression), spec)
    with pytest.raises(ValueError, match="SOURCE_PRESENTATION_CLIENT_HOOK_REQUIRED"):
        assert_canonical_java_target(source.replace("registerTankScreen();", 'System.out.println("started");'), spec)
    with pytest.raises(ValueError, match="SOURCE_PRESENTATION_CLIENT_HOOK_REQUIRED"):
        assert_canonical_java_target(source.replace("registerTankScreen();",
                                                    "if (false) registerTankScreen();"), spec)
    detached = source.replace("registerTankScreen();", "Other.registerTankScreen();")
    detached = detached.replace("private static final class View", 
        "private static class Other { static void registerTankScreen() {} } private static final class View")
    with pytest.raises(ValueError, match="SOURCE_PRESENTATION_CLIENT_HOOK_REQUIRED"):
        assert_canonical_java_target(detached, spec)
    hidden = source.replace('graphics.text(font, label, 2, 2, -1, false);',
                            'if (false) graphics.text(font, label, 2, 2, -1, false);')
    with pytest.raises(ValueError, match="SOURCE_PRESENTATION_LIVE_VALUE_REQUIRED"):
        assert_canonical_java_target(hidden, spec)
    overwritten = source.replace("graphics.text(font, label, 2, 2, -1, false);",
        'label = Component.literal("fixed"); graphics.text(font, label, 2, 2, -1, false);')
    with pytest.raises(ValueError, match="SOURCE_PRESENTATION_LIVE_VALUE_REQUIRED"):
        assert_canonical_java_target(overwritten, spec)
    unrelated = source.replace("Snapshot.pressure()", "0").replace(
        "private static int fixedPressure() { return 0; }",
        "private static int fixedPressure() { var label = Snapshot.pressure(); return 0; }")
    with pytest.raises(ValueError, match="SOURCE_PRESENTATION_LIVE_VALUE_REQUIRED"):
        assert_canonical_java_target(unrelated, spec)


def test_view_feature_depends_on_state_code_owned_by_a_different_requirement():
    from minecraft_mod_ai.authored_feature_implementation import compile_request_feature_jobs

    plan = _plan()
    original = plan.request_scope["requirements"][0]
    view = {**original, "requirement_id": "request_view", "implementation_role": "interface",
            "statement": "Display the live tank pressure."}
    plan.request_scope["requirements"].append(view)
    plan.structured_sections["resources_and_ui"]["specification"]["displayed_state"][0][
        "source_requirement_id"] = view["requirement_id"]
    modules, jobs = compile_request_feature_jobs(plan, adapter=host_target("26.2"),
        mod_id="tankdemo", package_name="test.tank", content_modules=(), content_jobs=())
    assert len(jobs) == 2
    assert modules[1].depends_on == (modules[0].module_id,)
    assert jobs[0].produces and set(jobs[1].requires) == set(jobs[0].produces)

    from minecraft_mod_ai.task_template_catalog import canonical_specification_input

    spec = canonical_specification_input(jobs[1].canonical_leaf, jobs[1].deterministic_inputs["_canonical_inputs"])
    triggers = json.loads(spec["bindings"]["source_presentation_triggers_json"])
    assert [row["requirement_id"] for row in triggers["requirements"]] == [original["requirement_id"], "request_view"]
    assert triggers["behaviors"][0]["trigger"] == "Player changes a tank valve"


def test_incremental_writer_can_read_every_source_record_without_expanding_each_turn():
    from minecraft_mod_ai.incremental_java_context import IncrementalJavaContext

    records = [{"record_ref": f"resources_and_ui.registries[{i}]", "record": {"identifier": f"tank_{i}"}}
               for i in range(35)]
    spec = {"bindings": {"source_platform_records_json": json.dumps(records)}}
    context = IncrementalJavaContext([], spec, {}, [])
    page = context.view({}, {}, {"members": []})["source_platform_records"]
    recovered = []
    while True:
        recovered.extend(page["records"])
        if page["next_offset"] is None:
            break
        page = context.lookup("@source_platform", page["next_offset"])
    assert recovered == records


@pytest.mark.parametrize("model_kind", [
    "registry + authored UI contract",
    "experimental data document",
    "게임 내 새 데이터와 상태 연결",
    "recipe_registry_bundle_live_state",
])
def test_source_data_obligations_are_not_routed_by_model_kind_words(model_kind):
    """Attempt independently verified source construction for any data kind."""
    from minecraft_mod_ai.source_platform_work import (
        source_platform_work, fully_routed_source_platform_refs,
    )
    plan = _plan()
    record = plan.structured_sections["resources_and_ui"]["specification"]["data_resources"][0]
    record["kind"] = model_kind
    attempt = source_platform_work(plan, host_target("26.2"), deterministic_kinds=())
    data = [row for row in attempt
            if row.concern_ref == "resources_and_ui.data_resources"]
    assert len(data) == 1
    assert data[0].side == "COMMON"
    assert data[0].record == record
    assert "resources_and_ui.data_resources" in fully_routed_source_platform_refs(
        plan, attempt)


def test_unknown_texture_not_misreported_as_generated_source():
    from minecraft_mod_ai.source_platform_work import source_platform_work
    plan = _plan(extra_asset={"kind": "free_form_texture",
                              "purpose": "New texture", "production_owner": "tank"})
    work = source_platform_work(plan, host_target("26.2"), deterministic_kinds=())
    assert not any(row.record_ref == "resources_and_ui.assets[1]" for row in work)



def test_unverified_network_worksheet_rows_become_actual_source_jobs(monkeypatch):
    """Typed packets and source-owned API work are disjoint even when mixed."""
    from minecraft_mod_ai.source_platform_work import (
        source_platform_work, fully_routed_source_platform_refs,
    )

    plan = _plan()
    owner = plan.request_scope["requirements"][0]["requirement_id"]
    plan.structured_sections["state_model"] = {
        "specification": {
            **{name: [] for name in DETAIL_RECORDS["state_model"]},
            "variables": [{
                "name": "pressure", "owner": "player", "type": "int",
                "default": "0", "unit": "unit", "domain": "nonnegative",
            }],
            "invariants": [], "transitions": [], "updates": [],
            "initialization": [], "cleanup": [], "concurrency": [],
            "inapplicable_concerns": [],
        },
        "constraint_evidence_refs": [],
    }
    sync = [
        {"state": "pressure", "recipients": ["player"], "trigger": "change",
         "source_requirement_id": owner},
        {"state": "external.machine_rate", "recipients": ["player"],
         "trigger": "change", "source_requirement_id": owner},
        {"state": "pressure", "recipients": ["DisplayPanel"],
         "trigger": "change", "source_requirement_id": owner},
    ]
    plan.structured_sections["authority_and_network"] = {
        "specification": {
            **{name: [] for name in DETAIL_RECORDS["authority_and_network"]},
            "synchronization": sync,
            "inapplicable_concerns": [],
        },
        "constraint_evidence_refs": [],
    }
    work = source_platform_work(plan, host_target("26.2"), deterministic_kinds=())
    routed = [row for row in work
              if row.concern_ref == "authority_and_network.synchronization"]
    assert [row.record_ref for row in routed] == [
        "authority_and_network.synchronization[1]",
        "authority_and_network.synchronization[2]",
    ]
    assert all(row.side == "COMMON" and row.requirement_id == owner for row in routed)
    assert "authority_and_network.synchronization" not in (
        fully_routed_source_platform_refs(plan, work))
    assert all(routed[i].record == sync[i+1] for i in range(2))
    # When no row authorizes typed packet generation, all source-owned rows
    # cover the concern, but *assignment* alone still is not implementation.
    sync[0]["recipients"] = ["DisplayPanel"]
    work = source_platform_work(plan, host_target("26.2"), deterministic_kinds=())
    assert "authority_and_network.synchronization" in (
        fully_routed_source_platform_refs(plan, work))
    # Native source work cannot be silently dropped when its original
    # requirement owner or Java producer backend cannot be verified.
    sync[1]["source_requirement_id"] = "unknown_other_requirement"
    with pytest.raises(ValueError, match="SOURCE_NETWORK_SYNC_REQUIREMENT_OWNER_UNVERIFIED"):
        source_platform_work(plan, host_target("26.2"), deterministic_kinds=())
    sync[1]["source_requirement_id"] = owner
    monkeypatch.setattr(
        "minecraft_mod_ai.source_platform_work._registered_source_job",
        lambda *_args: False,
    )
    with pytest.raises(ValueError, match="SOURCE_NETWORK_SYNC_PRODUCER_BACKEND_UNAVAILABLE"):
        source_platform_work(plan, host_target("26.2"), deterministic_kinds=())


def test_multiword_semantic_sync_is_bound_to_real_source_job():
    from minecraft_mod_ai.source_platform_work import (
        source_platform_work, fully_routed_source_platform_refs,
    )
    plan = _plan()
    owner = plan.request_scope["requirements"][0]["requirement_id"]
    record = {
        "state": "server-side validation before visible state changes",
        "recipients": ["player client", "world map client", "inventory client"],
        "trigger": "a request is made",
        "source_requirement_id": owner,
    }
    plan.structured_sections["authority_and_network"] = {
        "specification": {
            **{name: [] for name in DETAIL_RECORDS["authority_and_network"]},
            "synchronization": [record],
            "inapplicable_concerns": [],
        },
        "constraint_evidence_refs": [],
    }
    jobs = source_platform_work(plan, host_target("26.2"), deterministic_kinds=())
    matching = [job for job in jobs if job.record_ref ==
                "authority_and_network.synchronization[0]"]
    assert len(matching) == 1
    assert matching[0].side == "COMMON"
    assert matching[0].requirement_id == owner
    assert matching[0].record == record
    assert "authority_and_network.synchronization" in (
        fully_routed_source_platform_refs(plan, jobs))
    record["source_requirement_id"] = "unverified_owner"
    with pytest.raises(ValueError, match="SOURCE_NETWORK_SYNC_REQUIREMENT_OWNER_UNVERIFIED"):
        source_platform_work(plan, host_target("26.2"), deterministic_kinds=())


def test_asset_backend_gate_blocks_unassigned_visual_without_model_calls():
    from minecraft_mod_ai.production_backend_preflight import (
        assert_unassigned_asset_resources_have_backend,
    )
    plan = _plan(extra_asset={
        "kind": "texture", "purpose": "New art resource", "production_owner": "tank",
    })
    with pytest.raises(ValueError, match="SOURCE_RESOURCE_ASSET_PRODUCER_UNAVAILABLE"):
        assert_unassigned_asset_resources_have_backend(
            plan.structured_sections, (), deterministic_kinds=(),
        )


def test_asset_backend_gate_allows_only_all_bound_source_records():
    from minecraft_mod_ai.production_backend_preflight import (
        assert_unassigned_asset_resources_have_backend,
    )
    from minecraft_mod_ai.source_platform_work import source_platform_work
    plan = _plan()
    jobs = source_platform_work(
        plan, host_target("26.2"), deterministic_kinds=(),
    )
    assert len([r for r in jobs if r.concern_ref == "resources_and_ui.assets"]) == 1
    assert_unassigned_asset_resources_have_backend(
        plan.structured_sections, jobs, deterministic_kinds=(),
    )


def test_native_item_backend_cannot_claim_independent_texture():
    from minecraft_mod_ai.production_backend_preflight import (
        assert_unassigned_asset_resources_have_backend,
    )
    plan = _plan(extra_asset={
        "kind": "texture",
        "purpose": "Actual independent artwork",
        "production_owner": "artist",
    })
    with pytest.raises(ValueError, match="SOURCE_RESOURCE_ASSET_PRODUCER_UNAVAILABLE"):
        assert_unassigned_asset_resources_have_backend(
            plan.structured_sections, (), deterministic_kinds=("item", "block"),
        )



def test_broad_typed_data_cover_does_not_erase_unmaterialized_source_rows():
    """Module-level covers is a claim, not a per-resource artifact receipt."""
    from minecraft_mod_ai.source_platform_work import (
        source_platform_work, fully_routed_source_platform_refs,
    )

    original = _plan()
    owner = original.request_scope["requirements"][0]["requirement_id"]
    original.structured_sections["resources_and_ui"]["specification"][
        "data_resources"].append({
            "kind": "custom_registry", "purpose": "Second independent tank table",
            "owner": "tank", "source_requirement_id": owner,
        })
    # Both the requested data concern and a deterministic item backend can
    # exist, yet neither attests the bytes/content of these two data records.
    claim = {"platform_modules": [{
        "module_id": "item_claim", "kind": "item",
        "covers": ["resources_and_ui.data_resources"],
    }]}
    plan = replace(original, typed_plan_ir=claim)
    work = source_platform_work(
        plan, host_target("26.2"), deterministic_kinds=("item",))
    assert {row.record_ref for row in work
            if row.concern_ref == "resources_and_ui.data_resources"} == {
        "resources_and_ui.data_resources[0]",
        "resources_and_ui.data_resources[1]",
    }
    assert ("resources_and_ui.data_resources"
            in fully_routed_source_platform_refs(plan, work))


def test_presentation_uses_actual_producer_paths_without_requiring_publication_ports():
    from minecraft_mod_ai.authored_feature_implementation import _compile_presentation_job
    from minecraft_mod_ai.artifact_job import ArtifactJob
    from minecraft_mod_ai.source_platform_work import source_platform_work
    from minecraft_mod_ai.task_template_catalog import canonical_specification_input
    plan = _plan()
    adapter = host_target("26.2")
    features = plan.request_scope["requirements"]
    records = [row for row in source_platform_work(plan, adapter, deterministic_kinds=())
               if row.side == "CLIENT"]
    producer_path = "src/main/java/test/tank/ActualOwner.java"
    producer = ArtifactJob("real.owner", "fixture", "actual_owner", target_path=producer_path)
    runtime_path = "src/main/java/test/tank/AuthoredProgram.java"
    action_path = "src/client/java/test/tank/AuthoredActionsClient.java"
    _, job = _compile_presentation_job(
        plan, features, records, (producer,), (), adapter=adapter, mod_id="tankdemo",
        package_name="test.tank", runtime_java_paths=(runtime_path, action_path))
    bindings = canonical_specification_input(job.canonical_leaf,
        job.deterministic_inputs["_canonical_inputs"])["bindings"]
    expected = [runtime_path, action_path, producer_path]
    assert json.loads(bindings["required_content_source_paths_json"]) == expected
    assert json.loads(bindings["content_dependency_paths_json"]) == expected
    assert not job.requires
    assert not any("AuthoredNetworkClient" in path for path in expected)


def test_backend_availability_cannot_erase_code_owned_assets_or_live_display():
    from minecraft_mod_ai.source_platform_work import source_platform_work
    plan = _plan()
    claims = {"platform_modules": [
        {"module_id": "item_claim", "kind": "item",
         "covers": ["resources_and_ui.assets"]},
        {"module_id": "gui_claim", "kind": "gui",
         "covers": ["resources_and_ui.displayed_state"]},
    ]}
    plan = replace(plan, typed_plan_ir=claims)
    work = source_platform_work(
        plan, host_target("26.2"),
        deterministic_kinds=("item", "gui", "system-pack:gui-networking"))
    assigned = {row.record_ref for row in work}
    assert "resources_and_ui.assets[0]" in assigned
    assert "resources_and_ui.displayed_state[0]" in assigned


def test_registry_binding_is_not_discharged_by_a_generic_backend():
    from minecraft_mod_ai.source_platform_work import (
        source_platform_work, fully_routed_source_platform_refs,
    )
    plan = _plan()
    rows = plan.structured_sections["resources_and_ui"]["specification"]["registries"]
    rows.append({**rows[0], "identifier": "another_table",
                 "binding_requirement": "Resolve a different registered object"})
    plan = replace(plan, typed_plan_ir={"platform_modules": [{
        "module_id": "unrelated_item", "kind": "item",
        "covers": ["resources_and_ui.registries"],
    }]})
    work = source_platform_work(plan, host_target("26.2"),
                                deterministic_kinds=("item",))
    registry_work = [row for row in work if row.concern_ref == "resources_and_ui.registries"]
    assert [row.record for row in registry_work] == rows
    assert "resources_and_ui.registries" in fully_routed_source_platform_refs(plan, work)
    assert "resources_and_ui.registries" not in fully_routed_source_platform_refs(
        plan, tuple(row for row in work if row != registry_work[1]))


def test_presentation_does_not_count_detached_screen_or_constant_library_calls():
    from minecraft_mod_ai.canonical_java_target_contract import assert_canonical_java_target
    spec = {"side": "CLIENT", "leaf_id": "minecraft/screen/registration",
            "target_path": "src/client/java/test/ViewOwner.java", "bindings": {
                "minecraft_version": "26.2", "source_presentation_entrypoint": "test.ViewOwner",
                "source_platform_records_json": json.dumps([
                    {"record_ref": "resources_and_ui.displayed_state[0]", "record": {"state": "value"}},
                ])}}
    source = """package test;
public final class ViewOwner implements ClientModInitializer {
    public void onInitializeClient() { UiRegistry.register(View::new); }
    private static final class View extends Screen {
        public void extractRenderState(GuiGraphicsExtractor graphics, int x, int y, float d) {
            graphics.text(font, Component.literal("Value " + Snapshot.value()), 2, 2, -1, false);
        }
    }
}
"""
    assert_canonical_java_target(source, spec)
    for registration in (
        "new View(); UiRegistry.register(() -> {});",
        "UiRegistry.register(() -> { new View(); });",
    ):
        with pytest.raises(ValueError, match="SOURCE_PRESENTATION_LIVE_VALUE_REQUIRED"):
            assert_canonical_java_target(source.replace("UiRegistry.register(View::new);", registration), spec)
    for expression in ('Integer.parseInt("0")', 'java.lang.Math.abs(-2)',
                       'new StringBuilder("fixed").length()', 'false ? Snapshot.value() : 0'):
        with pytest.raises(ValueError, match="SOURCE_PRESENTATION_LIVE_VALUE_REQUIRED"):
            assert_canonical_java_target(source.replace("Snapshot.value()", "(" + expression + ")"), spec)
    assert_canonical_java_target(source.replace("Snapshot.value()", "Math.abs(Snapshot.value())"), spec)
