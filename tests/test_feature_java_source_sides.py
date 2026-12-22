"""Exercise feature lowering and both graph-edge representations across Fabric source sets."""
import json
from dataclasses import replace

import pytest

from minecraft_mod_ai.artifact_java_dependencies import JavaSourceSideMismatch
from minecraft_mod_ai.artifact_expansion import expand_facts_to_jobs
from minecraft_mod_ai.artifact_job import ArtifactJob
from minecraft_mod_ai.authored_feature_implementation import compile_request_feature_jobs
from minecraft_mod_ai.authored_plan import AuthoredPlan
from minecraft_mod_ai.complete_spec import ProductionModule
from minecraft_mod_ai.generation_source_recovery import approved_source_job_edges
from minecraft_mod_ai.host_version_catalog import host_target
from minecraft_mod_ai.prompt_fact_types import FactType, PromptFact
from minecraft_mod_ai.task_template_catalog import canonical_specification_input


def specification(job):
    return canonical_specification_input(job.canonical_leaf, job.deterministic_inputs["_canonical_inputs"])


@pytest.fixture
def feature_graph():
    adapter = host_target("26.2")
    plan = AuthoredPlan("Plant crops", "Saved", request_scope={
        "requirements": [{"requirement_id": "plant", "statement": "Plant crops",
                          "implementation_role": "gameplay"}],
        "behavior_requirements": [{"behavior_id": "plant_crop", "requirement_id": "plant",
            "intent": "Plant crops", "source_quote": "Plant crops", "trigger": "Player plants seeds",
            "effects": "Crop grows", "state_reads": [], "state_writes": []}],
    })
    screen = next(j for j in expand_facts_to_jobs(
        [PromptFact(fact_id="ui", fact_type=FactType.GUI_EXISTS, subject="kitchen")],
        mod_id="farm", package_name="example.farm", version_context=adapter.version_context,
    ) if j.canonical_leaf == "minecraft/screen/registration")
    return adapter, plan, screen


@pytest.mark.parametrize("legacy", [False, True])
def test_common_feature_binds_only_readable_content_in_all_views(feature_graph, legacy, tmp_path):
    adapter, plan, screen = feature_graph
    screen_spec = specification(screen)
    if legacy:  # Older projects place explicitly CLIENT generators in main.
        screen_spec["target_path"] = screen_spec["target_path"].replace("src/client/", "src/main/")
    host_path = "src/main/java/example/farm/Crop.java"
    host = ArtifactJob("crop.patch", "registry", "crop", target_path=host_path, produces=("crop.id",))
    client_path = "src/client/java/example/farm/Preview.java"
    preview = replace(host, job_id="crop.preview", target_path=client_path, produces=("crop.preview",))
    modules, jobs = compile_request_feature_jobs(
        plan, adapter=adapter, mod_id="farm", package_name="example.farm",
        content_modules=(ProductionModule("kitchen", "gui", {}), ProductionModule("crop", "item", {})),
        content_jobs=(screen, host, preview),
    )
    (feature,) = jobs
    assert set(modules[0].depends_on) == {"kitchen", "crop"}
    assert feature.requires == ("crop.id",)
    spec = specification(feature)
    bindings = spec["bindings"]
    assert json.loads(bindings["required_content_source_paths_json"]) == [host_path]
    assert json.loads(bindings["content_dependency_paths_json"]) == [host_path]
    assert json.loads(bindings["content_owner_classes_json"]) == [
        {"package_name": "example.farm", "class_name": "Crop"}]
    edges = approved_source_job_edges([screen, host, preview, feature])
    assert edges[feature.job_id] == {host.job_id}
    source = tmp_path / host_path
    source.parent.mkdir(parents=True)
    source.write_text("package example.farm; public class Crop {}")
    from minecraft_mod_ai.request_runtime_records import generated_owner_source_context
    assert [r["path"] for r in generated_owner_source_context(tmp_path, spec)] == [host_path]


@pytest.mark.parametrize("edge", ["required_path", "code_fragment", "receipt"])
def test_archived_cross_side_edges_are_checked_before_dispatch(feature_graph, edge):
    from minecraft_mod_ai.production_result_recovery import rebuild_incompatible_java_graph
    from types import SimpleNamespace

    adapter, plan, screen = feature_graph
    _, (common,) = compile_request_feature_jobs(
        plan, adapter=adapter, mod_id="farm", package_name="example.farm",
        content_modules=(), content_jobs=(),
    )
    spec = specification(common)
    if edge == "required_path":
        spec["bindings"]["required_content_source_paths_json"] = json.dumps([specification(screen)["target_path"]])
    else:
        common = replace(common, requires=(screen.produces[0 if edge == "receipt" else 1],))
    snapshot = SimpleNamespace(game_design={"_artifact_jobs": [j.to_dict() for j in (screen, common)]})
    if edge == "receipt":
        assert approved_source_job_edges([screen, common])[common.job_id] == {screen.job_id}
        assert rebuild_incompatible_java_graph(snapshot) is snapshot
    else:
        with pytest.raises(JavaSourceSideMismatch, match="COMMON_CLIENT_DEPENDENCY.*feature_plant.*Registration.java"):
            approved_source_job_edges([screen, common])
        # Without a sealed authored plan an invalid graph cannot be reconstructed.
        with pytest.raises(JavaSourceSideMismatch):
            rebuild_incompatible_java_graph(snapshot)


@pytest.mark.parametrize("linked", [True, False])
def test_transport_order_matches_declared_feature_consumption(feature_graph, linked):
    adapter, plan, _ = feature_graph
    packet = next(j for j in expand_facts_to_jobs(
        [PromptFact(fact_id="links", fact_type=FactType.NETWORK_PACKET, subject="links")],
        mod_id="farm", package_name="example.farm", version_context=adapter.version_context,
    ) if j.canonical_leaf == "minecraft/network_payload/registration")
    module = ProductionModule("links", "networking", {"requirement_refs": ["plant" if linked else "display"]})
    modules, (feature,) = compile_request_feature_jobs(
        plan, adapter=adapter, mod_id="farm", package_name="example.farm",
        content_modules=(module,), content_jobs=(packet,))
    assert ("links" in modules[0].depends_on) == linked
    assert (packet.job_id in approved_source_job_edges([packet, feature])[feature.job_id]) == linked
    for key in ("content_dependency_paths_json", "required_content_source_paths_json"):
        paths = json.loads(specification(feature)["bindings"][key])
        assert (specification(packet)["target_path"] in paths) == linked
