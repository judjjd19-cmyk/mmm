"""Verify the real extended-content recipe producer, not only its JSON schema."""

import json

from minecraft_mod_ai.extended_content_generator import _item_resources


def test_general_item_resource_with_ingredients_produces_materializable_recipe():
    files = _item_resources(
        "demo", "utility_item", "item",
        {"ingredients": ["minecraft:iron_ingot", "demo:binding"]},
    )
    path = "src/main/resources/data/demo/recipes/utility_item.json"
    assert path in files
    source = files[path]
    assert source.endswith("\\n")
    document = json.loads(source)
    assert document["type"] == "minecraft:crafting_shapeless"
    assert document["ingredients"] == [
        {"item": "minecraft:iron_ingot"}, {"item": "demo:binding"},
    ]
    assert document["result"]["item"] == "demo:utility_item"


def test_item_resource_without_ingredients_does_not_invent_recipe():
    files = _item_resources("demo", "simple_item", "item", {})
    assert not any("/recipes/" in path for path in files)
