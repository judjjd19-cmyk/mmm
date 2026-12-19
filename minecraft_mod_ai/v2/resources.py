"""Stage 2B: Deterministic Fabric 26.2 resource JSON and metadata emitters."""
from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def _write_json(path: Path, payload: Any) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path.as_posix()


def _qualify(ref: str, mod_id: str) -> str:
    return ref if ":" in ref else f"{mod_id}:{ref}"


def _write_item_assets(res_root: Path, mod_id: str, item_id: str, texture: str) -> list[str]:
    return [
        _write_json(
            res_root / "assets" / mod_id / "items" / f"{item_id}.json",
            {"model": {"type": "minecraft:model", "model": f"{mod_id}:item/{item_id}"}},
        ),
        _write_json(
            res_root / "assets" / mod_id / "models" / "item" / f"{item_id}.json",
            {"parent": "minecraft:item/generated", "textures": {"layer0": texture}},
        ),
    ]


def _write_block_assets(res_root: Path, mod_id: str, block: Mapping[str, Any]) -> list[str]:
    bid = block["id"]
    texture = "minecraft:block/wheat_stage7" if block["kind"] == "crop" else "minecraft:block/stone"
    return [
        _write_json(
            res_root / "assets" / mod_id / "blockstates" / f"{bid}.json",
            {"variants": {"": {"model": f"{mod_id}:block/{bid}"}}},
        ),
        _write_json(
            res_root / "assets" / mod_id / "models" / "block" / f"{bid}.json",
            {"parent": "minecraft:block/cube_all", "textures": {"all": texture}},
        ),
        _write_json(
            res_root / "assets" / mod_id / "items" / f"{bid}.json",
            {"model": {"type": "minecraft:model", "model": f"{mod_id}:block/{bid}"}},
        ),
    ]


def _write_recipe(res_root: Path, mod_id: str, recipe: Mapping[str, Any]) -> str:
    rid = recipe["id"]
    result = {"id": _qualify(recipe["result"], mod_id), "count": int(recipe["count"])}
    if recipe["type"] == "shapeless":
        body: dict[str, Any] = {
            "type": "minecraft:crafting_shapeless",
            "ingredients": [_qualify(ing, mod_id) for ing in recipe["ingredients"]],
            "result": result,
        }
    else:
        body = {
            "type": "minecraft:crafting_shaped",
            "pattern": list(recipe["pattern"]),
            "key": {sym: _qualify(val, mod_id) for sym, val in recipe["key"].items()},
            "result": result,
        }
    return _write_json(res_root / "data" / mod_id / "recipe" / f"{rid}.json", body)


def _update_fabric_mod_json(res_root: Path, spec: Mapping[str, Any], main_entrypoint: str) -> str:
    meta_path = res_root / "fabric.mod.json"
    if meta_path.is_file():
        data = json.loads(meta_path.read_text(encoding="utf-8"))
    else:
        data = {
            "schemaVersion": 1,
            "id": spec["mod_id"],
            "version": "${version}",
            "license": "CC0-1.0",
            "environment": "*",
            "depends": {
                "fabricloader": ">=0.19.0",
                "minecraft": "26.2",
                "java": ">=25",
                "fabric-api": "*",
            },
        }
    data["id"] = spec["mod_id"]
    data["name"] = spec["display_name"]
    data["description"] = spec["description"]
    entrypoints = data.get("entrypoints") if isinstance(data.get("entrypoints"), dict) else {}
    entrypoints["main"] = [main_entrypoint]
    data["entrypoints"] = entrypoints
    return _write_json(meta_path, data)


def emit_resources_v2(
    spec: Mapping[str, Any],
    project_root: Path,
    *,
    main_entrypoint: str,
    gametest_entrypoint: str,
) -> list[str]:
    """Emit all JSON assets, lang entries, recipes, and fabric.mod.json files."""
    mod_id = spec["mod_id"]
    res_root = project_root / "src" / "main" / "resources"
    written: list[str] = []
    lang: dict[str, str] = {}

    for item in spec["items"]:
        texture = "minecraft:item/wheat_seeds" if item["kind"] == "seed" else (
            "minecraft:item/apple" if item["kind"] == "food" else "minecraft:item/iron_ingot"
        )
        written.extend(_write_item_assets(res_root, mod_id, item["id"], texture))
        lang[f"item.{mod_id}.{item['id']}"] = item["display_name"]

    for block in spec["blocks"]:
        written.extend(_write_block_assets(res_root, mod_id, block))
        lang[f"block.{mod_id}.{block['id']}"] = block["display_name"]

    for effect in spec["status_effects"]:
        lang[f"effect.{mod_id}.{effect['id']}"] = effect["display_name"]

    written.append(_write_json(res_root / "assets" / mod_id / "lang" / "en_us.json", lang))
    for recipe in spec["recipes"]:
        written.append(_write_recipe(res_root, mod_id, recipe))

    written.append(_update_fabric_mod_json(res_root, spec, main_entrypoint))

    gt_meta = {
        "schemaVersion": 1,
        "id": f"{mod_id}_gametest",
        "version": "1.0.0",
        "name": f"{spec['display_name']} GameTests",
        "environment": "*",
        "entrypoints": {"fabric-gametest": [gametest_entrypoint]},
        "depends": {mod_id: "*"},
    }
    written.append(_write_json(project_root / "src" / "gametest" / "resources" / "fabric.mod.json", gt_meta))
    return written
