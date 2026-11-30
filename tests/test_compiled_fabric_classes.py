"""Regression coverage for registry-only and dangling entrypoint candidates."""
import json
from zipfile import ZipFile

from minecraft_mod_ai.compiled_fabric_classes import (
    missing_compiled_fabric_classes, required_authored_classes,
)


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
