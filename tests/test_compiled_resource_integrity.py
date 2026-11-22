"""Compiled JAR resource references are part of correctness, not ZIP CRC."""
from __future__ import annotations

import json
import zipfile

from minecraft_mod_ai.compiled_resource_integrity import (
    missing_compiled_resource_references,
)


def _jar(path, *, texture=False, broken_model=False):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("fabric.mod.json", json.dumps({"id": "demo"}))
        archive.writestr(
            "assets/demo/items/food.json",
            json.dumps({"model": {"type": "minecraft:model",
                                  "model": "demo:item/food"}}),
        )
        if not broken_model:
            archive.writestr(
                "assets/demo/models/item/food.json",
                json.dumps({"parent": "minecraft:item/generated",
                            "textures": {"layer0": "demo:item/food"}}),
            )
        if texture:
            archive.writestr("assets/demo/textures/item/food.png",
                             b"\x89PNG\r\n\x1a\nTEST")
    return path


def test_missing_owned_texture_detected_even_with_valid_jar_crc(tmp_path):
    jar = _jar(tmp_path / "bad.jar")
    with zipfile.ZipFile(jar) as archive:
        assert archive.testzip() is None
    assert missing_compiled_resource_references(jar, mod_id="demo") == (
        "assets/demo/textures/item/food.png",
    )


def test_owned_model_missing_before_texture_is_reported(tmp_path):
    jar = _jar(tmp_path / "missing-model.jar", broken_model=True)
    assert missing_compiled_resource_references(jar, mod_id="demo") == (
        "assets/demo/models/item/food.json",
    )


def test_local_model_texture_producer_satisfies_reference(tmp_path):
    jar = _jar(tmp_path / "good.jar", texture=True)
    assert missing_compiled_resource_references(jar, mod_id="demo") == ()


def test_vanilla_texture_reference_is_not_a_missing_mod_texture(tmp_path):
    jar = tmp_path / "vanilla.jar"
    with zipfile.ZipFile(jar, "w") as archive:
        archive.writestr(
            "assets/demo/models/item/food.json",
            json.dumps({"parent": "minecraft:item/generated",
                        "textures": {"layer0": "minecraft:item/iron_ingot"}}),
        )
    assert missing_compiled_resource_references(jar, mod_id="demo") == ()


def test_missing_owned_blockstate_model_is_reported(tmp_path):
    jar = tmp_path / "block.jar"
    with zipfile.ZipFile(jar, "w") as archive:
        archive.writestr(
            "assets/demo/blockstates/test.json",
            json.dumps({"variants": {"": {"model": "demo:block/test"}}}),
        )
    assert missing_compiled_resource_references(jar, mod_id="demo") == (
        "assets/demo/models/block/test.json",
    )
