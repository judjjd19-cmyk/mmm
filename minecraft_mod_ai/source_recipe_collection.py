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
    if not (callable(getattr(router, "generate_text", None))
            or callable(getattr(router, "generate_tool_decision", None))):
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
    identity = "recipe-collection-v2:" + sha256(
        json.dumps(source, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    saved = (progress or {}).get(identity)
    if saved is None:
        from .execution_contract_policy import PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING
        from .fixed_template_generation import generate_fixed_template_value
        from .model_output_atomicity_contract import effective_structured_output_token_ceiling

        def author(context, schema, instruction):
            return generate_fixed_template_value(
                router, "planner", (
                    {"role": "system", "content": instruction},
                    {"role": "user", "content": json.dumps(
                        {**source, **context}, sort_keys=True, ensure_ascii=False)},
                ), response_schema=schema, enable_tools=False)

        allowed = [row["id"] for row in item_rows]
        count_answer = author({}, {
            "type": "object", "properties": {
                "count": {"type": "integer", "enum": list(range(1, 25))},
            }, "required": ["count"], "additionalProperties": False,
        }, "Select the number of distinct recipes in this already chosen collection. "
           "Cover the original request using the supplied item identities.")
        count = count_answer["count"]
        if type(count) is not int or not 1 <= count <= 24:
            raise ValueError("SOURCE_RECIPE_COLLECTION_CARDINALITY_INVALID")
        item = {"type": "object", "properties": {
            "recipe_id": {"type": "string", "minLength": 2, "maxLength": 64,
                          "pattern": r"^[a-z][a-z0-9_]*$"},
            "kind": {"type": "string", "enum": ["crafting_recipe", "smelting_recipe"]},
            "ingredients": {"type": "array", "minItems": 1, "maxItems": 9,
                            "items": {"type": "string", "enum": allowed}},
            "result": {"type": "string", "enum": allowed},
        }, "required": ["recipe_id", "kind", "ingredients", "result"], "additionalProperties": False}

        def page_schema(size):
            return {"type": "object", "properties": {
                "recipes": {"type": "array", "minItems": size, "maxItems": size, "items": item},
            }, "required": ["recipes"], "additionalProperties": False}

        page_size = count
        while effective_structured_output_token_ceiling(
                page_schema(page_size), absolute_ceiling=None) > PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING:
            page_size -= 1
            if page_size == 0:
                raise ValueError("SOURCE_RECIPE_RECORD_OUTPUT_EXCEEDS_MODEL_PAGE")
        recipes = []
        for offset in range(0, count, page_size):
            size = min(count - offset, page_size)
            page = author({"count": count, "offset": offset, "accepted_recipes": recipes},
                page_schema(size),
                "Fill this page of the selected collection using only the supplied item IDs. "
                "Each new recipe has a stable ID and consumes the supplied ingredients to produce its output. "
                "Keep accepted recipes unchanged. Match the original request and the assigned row count.")
            added = page.get("recipes")
            if not isinstance(added, list) or len(added) != size:
                raise ValueError("SOURCE_RECIPE_COLLECTION_PAGE_COUNT_INVALID")
            recipes.extend(added)
        saved = {"recipes": recipes}
    if not isinstance(saved, Mapping) or set(saved) != {"recipes"}:
        raise ValueError("SOURCE_RECIPE_COLLECTION_RESPONSE_INVALID")
    recipes = saved["recipes"]
    if not isinstance(recipes, list) or not 1 <= len(recipes) <= 24:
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
    members = sorted(node["entity_id"] for node in result)
    for node in result:
        node["source_recipe_collection_members"] = members
    if (progress or {}).get(identity) is None:
        payload = {"recipes": [dict(recipe) for recipe in recipes]}
        if checkpoint is not None:
            checkpoint(identity, payload)
        elif isinstance(progress, dict):
            progress[identity] = payload
    return result
