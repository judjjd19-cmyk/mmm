"""Regression coverage for registry-only and dangling entrypoint candidates."""
import json
from types import SimpleNamespace
from zipfile import ZipFile

from minecraft_mod_ai.compiled_fabric_classes import (
    missing_compiled_fabric_classes, required_authored_classes,
)
from minecraft_mod_ai.progressive_builds import has_publishable_generation_prefix


def test_missing_client_entrypoint_is_not_a_valid_build(tmp_path):
    path = tmp_path / "mod.jar"
    with ZipFile(path, "w") as archive:
        archive.writestr("fabric.mod.json", json.dumps({"id": "test", "entrypoints": {
            "main": ["demo.Main"], "client": [{"adapter": "default", "value": "demo.Client::init"}]
        }}))
        archive.writestr("demo/Main.class", b"test")
    with ZipFile(path) as archive:
        assert missing_compiled_fabric_classes(archive) == ("demo/Client.class",)


def test_approved_classes_include_client_and_feature_owners():
    manifest = {"typed_program": {
        "capabilities": ["ui.invoke_source_action"],
        "dry_compile": {"paths": ["src/client/java/demo/Client.java"]}},
        "request_feature_units": [{"module_id": "f", "path": "src/main/java/demo/Feature.java"}]}
    assert required_authored_classes(manifest) == {"demo/Client.class", "demo/Feature.class"}


def test_partial_candidate_needs_actual_feature_and_exposed_ui_closure():
    def node(name, kind, deps=()):
        return SimpleNamespace(node_id=name, dependencies=deps, payload={
            "kind": "module-shard", "generation_stage": "content",
            "members": [{"module_id": name, "kind": kind,
                         "config": {"integration_type": "artifact_graph_owned"} if kind == "integration" else {}}]})
    graph = (node("item", "item", ("prepare-project",)),
             node("first", "integration", ("item", "prepare-project")),
             node("second", "integration", ("first",)))
    manifest = {"request_feature_units": [{"module_id": "first"}, {"module_id": "second"}]}
    assert not has_publishable_generation_prefix(graph, ("item",), manifest)
    assert has_publishable_generation_prefix(graph, ("item", "first"), manifest)
    manifest["typed_program"] = {"capabilities": ["ui.invoke_source_action"]}
    assert not has_publishable_generation_prefix(graph, ("item", "first"), manifest)
    assert has_publishable_generation_prefix(graph, ("item", "first", "second"), manifest)
