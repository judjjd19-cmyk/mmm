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
    source_record_index: int, router, owns_record=True, progress=None, checkpoint=None,
    runtime_conversions=None, required_recipe=False, runtime_only=False,
    execution_behaviors=(),
) -> list[dict]:
    if not callable(getattr(router, "generate_text", None)):
        return []
    item_rows = [
        {"id": name, "role": str(item.get("role") or ""),
         "source_clauses": list(item.get("source_clauses") or ()),
         "requirement_refs": list(item.get("requirement_refs") or ()),
         "obligations": list(item.get("implementation_obligations") or ())}
        for name, item in sorted(entities.items())
        if item.get("kind") == "item"
    ]
    if len(item_rows) < 2:
        if required_recipe:
            raise ValueError("SOURCE_RECIPE_DISTINCT_ITEM_TARGETS_REQUIRED")
        return []
    source = {
        "original_requirement": original_requirement,
        "exact_source_record": dict(row),
        "source_execution_behaviors": list(execution_behaviors),
        "materialized_item_targets": item_rows,
    }
    digest = sha256(
        json.dumps(source, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    identity = "recipe-collection-v7:" + ("required:" if required_recipe else "optional:") + ("runtime:" if runtime_only else "mixed:") + digest
    saved = (progress or {}).get(identity)
    if saved is None:
        from .fixed_template_generation import generate_fixed_template_value

        # A conversion is a directed relation. First establish its result
        # ports, then author incoming ingredients for each actual result.
        # The result cannot occur in its own ingredient domain; do not ask
        # the model to predict two dependent free indices in one response.
        item_refs = list(range(len(item_rows)))
        def select(stage, context, schema):
            return generate_fixed_template_value(
                router, "planner", (
                    {"role": "system", "content": (
                        "Author item conversions from the exact source record and owned execution "
                        "conditions. Use the listed indices, not names invented for new items. "
                        + stage)},
                    {"role": "user", "content": json.dumps(context, sort_keys=True, ensure_ascii=False)},
                ), response_schema=schema, enable_tools=False,
                description="Author source-owned directed item conversion",
            )
        # Group equivalent provenance once instead of repeating identical
        # requirement text for every target. IDs still refer to the exact
        # materialized item table and can belong to multiple original duties.
        groups = {}
        target_rows = []
        for index, item in enumerate(item_rows):
            evidence = {key: value for key, value in item.items() if key != "id"}
            key = json.dumps(evidence, sort_keys=True, ensure_ascii=False)
            if key not in groups:
                groups[key] = {"group": len(groups), **evidence}
            target_rows.append({"index": index, "id": item["id"],
                                "group": groups[key]["group"]})
        context = {**source, "materialized_item_targets": target_rows,
                   "target_provenance_groups": list(groups.values())}
        # A variable-length list of free integer indices encouraged copying
        # the entire catalogue and consumed the output budget on indentation.
        # Instead every decision belongs to one known candidate, with no
        # repeated indices, missing candidates, or manufactured item count.
        # Separate candidates by provenance so each page has a focused duty.
        result_indices = []
        for group in groups.values():
            candidates = [item for item in target_rows if item["group"] == group["group"]]
            for start in range(0, len(candidates), 4):
                page = candidates[start:start + 4]
                fields = {"p" + str(i): {"type": "boolean"}
                          for i in range(len(page))}
                schema = {"type": "object", "properties": fields,
                          "required": list(fields), "additionalProperties": False}
                answer = select(
                    "Decide separately for each named slot whether the item is a produced "
                    "result of this exact conversion. True means this item is actually "
                    "granted or created by the conversion, not merely consumed, displayed, "
                    "registered, or referenced. False means it is not a result. "
                    "The provenance describes why each item exists. Use the item's identity "
                    "and source evidence, including its role in other requirements. "
                    "Do not copy the catalogue or select a result merely because it exists.",
                    {**context, "materialized_item_targets": [
                        {"slot": slot, **item} for slot, item in zip(fields, page)],
                     "target_provenance_groups": [group]}, schema)
                result_indices.extend(item["index"] for slot, item in zip(fields, page)
                                      if answer[slot])
        # The existing collection bound remains an authoring capacity limit,
        # not a target for how many items should be produced.
        if len(result_indices) > 24:
            raise ValueError("SOURCE_RECIPE_COLLECTION_REQUIRES_DECOMPOSITION")
        if required_recipe and not result_indices:
            raise ValueError("SOURCE_RECIPE_COLLECTION_CARDINALITY_INVALID")
        recipes = []
        allowed = [item["id"] for item in item_rows]
        for ordinal, output_index in enumerate(result_indices):
            output = allowed[output_index]
            ingredient_refs = [index for index in item_refs if index != output_index]
            owners = ["runtime_action"] if runtime_only else ["vanilla_recipe", "runtime_action"]
            fields = {
                "kind": {"type": "string", "enum": ["crafting_recipe", "smelting_recipe"]},
                "execution_owner": {"type": "string", "enum": owners},
                "ingredients": {"type": "array", "minItems": 1, "maxItems": 24,
                                "items": {"type": "integer", "enum": ingredient_refs}},
            }
            schema = {"type": "object", "properties": {"recipes": {
                "type": "array", "minItems": 1,
                "maxItems": 24 - len(recipes) - (len(result_indices) - ordinal - 1),
                "items": {"type": "object", "properties": fields,
                          "required": list(fields), "additionalProperties": False}}},
                "required": ["recipes"], "additionalProperties": False}
            authored = select(
                "The output is fixed. Author the incoming ingredient combination(s) for this "
                "output only, with repeated indices for multiplicity. Use vanilla_recipe only "
                "when the exact source permits the ordinary native mechanism independently of "
                "custom state, triggers, actors, timing and live conditions; otherwise runtime_action. "
                "A registry mapping alone is not permission for native crafting or smelting. "
                "Return every genuinely distinct alternative conversion for this output.",
                {**context, "fixed_result": {"index": output_index, **item_rows[output_index]},
                 "ingredient_candidate_indices": ingredient_refs},
                schema)
            for recipe in authored["recipes"]:
                ingredients = [allowed[index] for index in recipe["ingredients"]]
                kind = recipe["kind"]
                suffix = sha256(json.dumps([kind, ingredients, output]).encode()).hexdigest()[:10]
                recipes.append({"recipe_id": canonical_spec_id(output[:40] + "_" + suffix),
                                "ingredients": ingredients, "result": output, "kind": kind,
                                "execution_owner": recipe["execution_owner"]})
        saved = {"recipes": recipes}
    if not isinstance(saved, Mapping) or set(saved) != {"recipes"}:
        raise ValueError("SOURCE_RECIPE_COLLECTION_RESPONSE_INVALID")
    recipes = saved["recipes"]
    if (not isinstance(recipes, list) or len(recipes) > 24
            or (required_recipe and not recipes)):
        raise ValueError("SOURCE_RECIPE_COLLECTION_CARDINALITY_INVALID")
    allowed = {item["id"] for item in item_rows}
    # A mixed collection cannot discharge the original runtime source record.
    # Only independent native recipe files are materialized here. The original
    # record stays in the runtime producer graph for all guarded conversions.
    fully_native = bool(recipes) and owns_record and all(isinstance(recipe, Mapping) and
        recipe.get("execution_owner") == "vanilla_recipe" for recipe in recipes)
    used_names, used_signatures = set(), set()
    result = []
    for recipe in recipes:
        if not isinstance(recipe, Mapping) or set(recipe) != {
                "recipe_id", "kind", "execution_owner", "ingredients", "result"}:
            raise ValueError("SOURCE_RECIPE_COLLECTION_ROW_INVALID")
        name, kind, ingredients, output = (
            recipe["recipe_id"], recipe["kind"],
            recipe["ingredients"], recipe["result"],
        )
        if (not isinstance(name, str)
                or re.fullmatch(r"[a-z][a-z0-9_]{1,63}", name) is None
                or name in used_names
                or recipe["execution_owner"] not in (
                    {"runtime_action"} if runtime_only else {"vanilla_recipe", "runtime_action"})
                or kind not in {"crafting_recipe", "smelting_recipe"}
                or not isinstance(ingredients, list)
                or not 1 <= len(ingredients) <= (
                    24 if recipe["execution_owner"] == "runtime_action"
                    else (1 if kind == "smelting_recipe" else 9)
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
        if recipe["execution_owner"] == "runtime_action":
            if runtime_conversions is not None:
                # Retain the actual item IDs for the runtime producer. Do not
                # make a vanilla recipe, and do not discharge the action.
                runtime_conversions.setdefault(str(source_record_index), []).append({
                    "recipe_id": name, "ingredients": list(ingredients), "result": output,
                    "source_requirement_id": row["source_requirement_id"],
                    "source_record_sha256": sha256(data_resource_source_json(row).encode("utf-8")).hexdigest(),
                })
            continue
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
            **({"recipe_collection_size": len(recipes)} if fully_native else {}),
            "recipe_collection_ingredients": list(ingredients),
            "recipe_collection_links": [
                *[{"relation_type": "consumes",
                   "source_id": entity_id, "target_id": target}
                  for target in dict.fromkeys(ingredients)],
                {"relation_type": "produces",
                 "source_id": entity_id, "target_id": output},
            ],
        })
    if (progress or {}).get(identity) is None:
        payload = {"recipes": [
            dict(recipe) for recipe in recipes
        ]}
        if checkpoint is not None:
            checkpoint(identity, payload)
        elif isinstance(progress, dict):
            progress[identity] = payload
    return result


def runtime_conversion_record(row, index, design):
    """Transfer the already authored, original-row-bound conversion table.

    This augments a production input, not the approved original worksheet.
    The original record stays routed to the actual runtime action.
    """
    conversions = design.get("_runtime_item_conversions", {}).get(str(index))
    if not conversions:
        return row
    source_hash = sha256(data_resource_source_json(row).encode("utf-8")).hexdigest()
    allowed = {item.get("entity_id") for item in design.get("_content_entities", ())
               if isinstance(item, Mapping) and item.get("kind") == "item"}
    mod_id = design.get("_mod_id")
    if mod_id is not None and (not isinstance(mod_id, str) or not re.fullmatch(r"[a-z0-9_.-]+", mod_id)):
        raise ValueError("RUNTIME_CONVERSION_MOD_ID_INVALID")
    def registry_id(item):
        return f"{mod_id}:{item}" if mod_id else item
    values = {}
    for conversion in conversions:
        if (conversion.get("source_record_sha256") != source_hash
                or conversion.get("source_requirement_id") != row.get("source_requirement_id")
                or not conversion.get("ingredients")
                or not set(conversion["ingredients"]) <= allowed
                or conversion.get("result") not in allowed
                or conversion["recipe_id"] in values):
            raise ValueError("RUNTIME_CONVERSION_SOURCE_OWNER_DRIFT")
        values[conversion["recipe_id"]] = {
            "ingredients": [registry_id(item) for item in conversion["ingredients"]],
            "result": registry_id(conversion["result"]),
        }
    return {**row, "runtime_conversion_table": values}
