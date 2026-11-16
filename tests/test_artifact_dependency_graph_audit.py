"""Dependency-closure evidence is invalid if a resource cannot be parsed."""
import pytest

from minecraft_mod_ai.artifact_dependency_graph import ArtifactDependencyGraph


@pytest.mark.parametrize("kind_path", [
    "src/main/resources/assets/demo/models/item/gadget.json",
    "src/main/resources/assets/demo/blockstates/gadget.json",
    "src/main/resources/data/demo/recipes/gadget.json",
    "src/main/resources/data/demo/loot_tables/gadget.json",
    "src/main/resources/data/demo/tags/items/gadget.json",
    "src/main/resources/fabric.mod.json",
    "src/main/resources/demo.mixins.json",
])
def test_malformed_json_never_proves_complete_artifact_closure(kind_path):
    graph = ArtifactDependencyGraph.build_from_files(
        {kind_path: '{"parent": "demo:block/broken"'},
        target_context={"target_modid": "demo"},
    )
    assert not graph.is_closure_complete([kind_path])
    failures = [edge for edge in graph.unresolved_edges if edge.source_id == kind_path]
    assert len(failures) == 1
    assert failures[0].relation == "artifact_parse"
    assert failures[0].reason == "INVALID_JSON"


def test_source_environment_and_fqcn_are_derived_from_source_set_not_class_name():
    ordinary = "src/main/java/demo/ClientInventory.java"
    client = "src/client/java/demo/ClientRenderer.java"
    server = "src/server/java/demo/ServerClock.java"
    graph = ArtifactDependencyGraph.build_from_files({
        ordinary: "package demo; class ClientInventory {}",
        client: "package demo; class ClientRenderer {}",
        server: "package demo; class ServerClock {}",
    })
    assert graph.nodes[ordinary].environment == "common"
    assert graph.nodes[ordinary].logical_id == "demo.ClientInventory"
    assert graph.nodes[client].environment == "client"
    assert graph.nodes[client].logical_id == "demo.ClientRenderer"
    assert graph.nodes[server].environment == "server"
    assert graph.nodes[server].logical_id == "demo.ServerClock"


def test_valid_external_minecraft_model_parent_remains_nonblocking():
    path = "src/main/resources/assets/demo/models/item/gadget.json"
    graph = ArtifactDependencyGraph.build_from_files({
        path: '{"parent":"minecraft:item/generated"}',
    }, target_context={"target_modid": "demo"})
    assert graph.is_closure_complete([path])
