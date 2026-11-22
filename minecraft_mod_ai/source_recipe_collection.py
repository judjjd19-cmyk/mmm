"""Source-owned recipe collections become concrete resource nodes, not one fake registry.

One worksheet row can describe multiple executable recipes. The primary
content vocabulary deliberately excludes recipe nodes, and the old resource
fallback only supported one explicitly named recipe. This producer binds an
original exact source row to EXISTING item identifiers and supplies the
consumes/produces relations to the standard recipe resource compiler.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from hashlib import sha256

from .authored_content_contract import data_resource_source_json
from .spec_identity import canonical_spec_id


def materialize_recipe_collection(
    row: Mapping, original_requirement: str,
    entities: Mapping[str, Mapping], *,
    source_record_index: int, router, progress=None, checkpoint=None,
) -> list[dict]:
    if not callable(getattr(router, "generate_text", None)):
        return []
    item_rows = [
        {"id": name, "role": str(item.get("role") or "")}
        for name, item in sorted(entities.items())
        if item.get("kind") == "item"
    ]
    if not item_rows:
        return []
    source = {
        "original_requirement": original_requirement,
        "exact_source_record": dict(row),
        "materialized_item_targets": item_rows,
    }
    identity = "recipe-collection-v1:" + sha256(
        json.dumps(source, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    saved = (progress or {}).get(identity)
    if saved is None:
        from .fixed_template_generation import generate_fixed_template_value

        allowed = [row["id"] for row in item_rows]
        schema = {
            "type": "object",
            "properties": {
                "role": {"type": "string", "enum": ["not_recipes", "recipe_collection"]},
                "recipes": {
                    "type": "array", "maxItems": 24,
                    "items": {
                        "type": "object",
                        "properties": {
                            "recipe_id": {
                                "type": "string", "minLength": 2, "maxLength": 64,
                                "pattern": r"^[a-z][a-z0-9_]*$",
                            },
                            "kind": {
                                "type": "string", "enum": [
                                    "crafting_recipe", "smelting_recipe",
                                ],
                            },
                            "ingredients": {
                                "type": "array", "minItems": 1, "maxItems": 9,
                                "items": {"type": "string", "enum": allowed},
                            },
                            "result": {"type": "string", "enum": allowed},
                        },
                        "required": [
                            "recipe_id", "kind", "ingredients", "result",
                        ],
                        "additionalProperties": False,
                    },
                },
            },
            "required": ["role", "recipes"], "additionalProperties": False,
        }
        saved = generate_fixed_template_value(
            router, "planner", (
                {"role": "system", "content": (
                    "Classify the ORIGINAL resource: is this one source-owned "
                    "collection of independent executable Minecraft recipes? "
                    "A generic registry, table, UI model, or individual recipe "
                    "is NOT a recipe collection. If not, select not_recipes "
                    "and empty recipes. Otherwise supply concrete original "
                    "ingredient/output relations using ONLY the actual "
                    "registered item identities in the source data. Do not "
                    "invent IDs, API members, or another feature."
                )},
                {"role": "user", "content": json.dumps(
                    source, sort_keys=True, ensure_ascii=False)},
            ),
            response_schema=schema, enable_tools=False,
            description="Author item-bound recipes from a source-owned collection",
        )
    if not isinstance(saved, Mapping) or set(saved) != {"role", "recipes"}:
        raise ValueError("SOURCE_RECIPE_COLLECTION_RESPONSE_INVALID")
    role, recipes = saved["role"], saved["recipes"]
    if (role not in {"not_recipes", "recipe_collection"}
            or not isinstance(recipes, list) or len(recipes) > 24
            or (role == "not_recipes" and recipes)
            or (role == "recipe_collection" and not recipes)):
        raise ValueError("SOURCE_RECIPE_COLLECTION_CARDINALITY_INVALID")
    allowed = {item["id"] for item in item_rows}
    used_names, used_signatures = set(), set()
    result = []
    for recipe in recipes:
        if not isinstance(recipe, Mapping) or set(recipe) != {
                "recipe_id", "kind", "ingredients", "result"}:
            raise ValueError("SOURCE_RECIPE_COLLECTION_ROW_INVALID")
        name, kind, ingredients, output = (
            recipe["recipe_id"], recipe["kind"],
            recipe["ingredients"], recipe["result"],
        )
        if (not isinstance(name, str)
                or re.fullmatch(r"[a-z][a-z0-9_]{1,63}", name) is None
                or name in used_names
                or kind not in {"crafting_recipe", "smelting_recipe"}
                or not isinstance(ingredients, list)
                or not 1 <= len(ingredients) <= (
                    1 if kind == "smelting_recipe" else 9
                )
                or any(not isinstance(item, str) or item not in allowed
                       for item in ingredients)
                or not isinstance(output, str) or output not in allowed
                or output in ingredients):
            raise ValueError("SOURCE_RECIPE_COLLECTION_OWNERSHIP_INVALID")
        signature = (kind, tuple(sorted(ingredients)), output)
        if signature in used_signatures:
            raise ValueError("SOURCE_RECIPE_COLLECTION_DUPLICATE")
        used_signatures.add(signature)
        used_names.add(name)
        marker = sha256(json.dumps([
            source_record_index, dict(row), recipe,
        ], sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:12]
        entity_id = canonical_spec_id(name[:30] + "_recipe_" + marker)
        requirement_id = str(row["source_requirement_id"])
        source_digest = sha256(data_resource_source_json(row).encode("utf-8")).hexdigest()
        result.append({
            "entity_id": entity_id, "kind": kind, "role": name,
            "requirement_refs": [requirement_id],
            "source_clauses": [original_requirement],
            "implementation_obligations": [
                original_requirement, "recipe resource " + name,
            ],
            "host_derived_resource_definition": True,
            "source_resource_record_index": source_record_index,
            "source_resource_record_sha256": source_digest,
            "recipe_collection_links": [
                *[{"relation_type": "consumes",
                   "source_id": entity_id, "target_id": target}
                  for target in dict.fromkeys(ingredients)],
                {"relation_type": "produces",
                 "source_id": entity_id, "target_id": output},
            ],
        })
    # Every member carries the entire declared group identity. Later coverage
    # requires *all* checked recipe facts and modules; deleting a single member
    # cannot turn an incomplete collection into one accepted recipe.
    member_ids = sorted(node["entity_id"] for node in result)
    manifest = [
        {"entity_id": node["entity_id"], "kind": node["kind"],
         "links": node["recipe_collection_links"]}
        for node in sorted(result, key=lambda node: node["entity_id"])
    ]
    receipt = sha256(json.dumps(
        manifest, sort_keys=True, ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    for node in result:
        node["source_recipe_collection_member_ids"] = list(member_ids)
        node["source_recipe_collection_receipt_sha256"] = receipt
    if (progress or {}).get(identity) is None:
        payload = {"role": role, "recipes": [
            dict(recipe) for recipe in recipes
        ]}
        if checkpoint is not None:
            checkpoint(identity, payload)
        elif isinstance(progress, dict):
            progress[identity] = payload
    return result
