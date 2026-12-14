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
from collections.abc import Mapping, MutableMapping
from copy import deepcopy
from hashlib import sha256

from .authored_content_contract import data_resource_source_json
from .spec_identity import canonical_spec_id

# Local Block registrations already publish a BlockItem in the Item registry.
# External vanilla references are kept namespaced, not recreated as mod items.
_RECIPE_ITEM_KINDS = {"item", "block"}
_VANILLA_ITEM_ID = re.compile(r"minecraft:[a-z0-9_./-]+\Z")


def _repair_conversion_inputs(router, row, original_requirement, catalogue, resolved, *,
                              registry_records=(), execution_behaviors=(),
                              progress=None, checkpoint=None):
    from .conversion_dependencies import repair_material_frontier
    from .fixed_template_generation import generate_fixed_template_value
    from .token_budgeted_text import token_budgeted_array
    from jsonschema import Draft202012Validator
    roots = {name for name, item in catalogue.items()
             if item.get("kind") in _RECIPE_ITEM_KINDS}

    def choose_inputs(index, blocked, choices):
        owner, kind, old_inputs, output, details = blocked
        if not choices:
            raise ValueError("MATERIAL_CONVERSION_BASE_MATERIAL_REQUIRED: " + output)
        ingredients = {"type": "string", "enum": choices}
        schema = {"type": "object", "properties": {"ingredients": (
            {"type": "array", "items": ingredients, "minItems": 1,
             "maxItems": 1 if kind == "smelting_recipe" else 9}
            if owner == "vanilla_recipe" else token_budgeted_array(ingredients, min_items=1))},
            "required": ["ingredients"], "additionalProperties": False}
        context = {"original_requirement": original_requirement,
                   "exact_source_record": dict(row),
                   "source_registry_definitions": list(registry_records),
                   "source_execution_behaviors": list(execution_behaviors),
                   "blocked_result": output, "result_role": catalogue.get(output),
                   "original_inputs": old_inputs, "runtime_details": details,
                   "available_materials": {name: catalogue.get(name, {"entity_id": name})
                                           for name in choices},
                   "other_conversions": resolved}
        key = "material-frontier-v1:" + sha256(json.dumps(
            [context, schema], ensure_ascii=False, sort_keys=True).encode()).hexdigest()
        answer = (progress or {}).get(key)
        if answer is None:
            answer = generate_fixed_template_value(
                router, "planner", (
                    {"role": "system", "content": (
                        "Repair the input ports of ONE unreachable item conversion. "
                        "Its result, execution owner, other conversions and metadata "
                        "are fixed. Select only the actual materials required by "
                        "the original source from the available material IDs. "
                        "Preserve the requested quantity through repeated IDs. "
                        "Do not substitute the result for an input, invent a "
                        "registry identity or replace a required distinct material "
                        "with an unrelated one. A guarded runtime conversion must "
                        "remain guarded. This is a material dependency repair, "
                        "not a new feature or code generation.")},
                    {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
                ), response_schema=schema, enable_tools=False,
                description="Resolve unreachable material producer inputs")
            Draft202012Validator(schema).validate(answer)
            if checkpoint is not None:
                checkpoint(key, answer)
            elif isinstance(progress, dict):
                progress[key] = answer
        Draft202012Validator(schema).validate(answer)
        return answer["ingredients"]

    return repair_material_frontier(resolved, roots, choose_inputs)


def recipe_source_context(row, original_requirement, entities, *,
                          execution_behaviors=(), registry_records=()):
    """Identical original source evidence at every representation boundary."""
    item_rows = [
        {"id": name, "kind": item["kind"], "role": str(item.get("role") or ""),
         "source_clauses": list(item.get("source_clauses") or ()),
         "requirement_refs": list(item.get("requirement_refs") or ()),
         "obligations": list(item.get("implementation_obligations") or ())}
        for name, item in sorted(entities.items())
        if item.get("kind") in _RECIPE_ITEM_KINDS
    ]
    source = {
        "original_requirement": original_requirement,
        "exact_source_record": dict(row),
        "source_execution_behaviors": list(execution_behaviors),
        "source_registry_definitions": list(registry_records),
        "materialized_item_targets": item_rows,
    }
    return source


def materialize_recipe_collection(
    row: Mapping, original_requirement: str,
    entities: Mapping[str, Mapping], *,
    source_record_index: int, router, owns_record=True, progress=None, checkpoint=None,
    runtime_conversions=None, required_recipe=False, runtime_only=False,
    execution_behaviors=(), registry_records=(), require_resource_authority=False,
    resource_role=None, material_sources=None,
) -> list[dict]:
    if not callable(getattr(router, "generate_text", None)):
        return []
    source = recipe_source_context(row, original_requirement, entities,
                                   execution_behaviors=execution_behaviors,
                                   registry_records=registry_records)
    item_rows = source["materialized_item_targets"]
    # Generic data resources must obtain their source execution role BEFORE
    # requesting any recipe rows. A lookup retains its normal data owner and
    # cannot even propose a synthetic registered item or conversion edge.
    if require_resource_authority:
        from .conversion_material_admission import resolve_resource_role
        if resource_role is None:
            resource_role = resolve_resource_role(router, source, progress=progress, checkpoint=checkpoint)
        if resource_role == "read_only_data":
            if required_recipe:
                raise ValueError("SOURCE_RECIPE_REQUIRED_MATERIAL_TRANSFER_MISSING")
            return []
        if resource_role != "material_transfer":
            raise ValueError("MATERIAL_RESOURCE_ROLE_INVALID")
        # The source already owns an actual material conversion. Empty output
        # is not an optional representation of that source.
        required_recipe = True
    elif required_recipe:
        # Explicit source recipe declarations are material authorities.
        resource_role = "material_transfer"
    # Resource role remains source-local. Actual material identity
    # authoring may also see independent original material producers.
    if material_sources:
        # The exact local execution records are already present. Cross-owner
        # output records are sufficient identity context; the later source
        # binder reviews the complete acquisition catalogue independently.
        source["material_producer_records"] = {
            ref: deepcopy(witness) for ref, witness in material_sources.items()
            if witness["requirement_id"] != row.get("source_requirement_id")
            and (witness["source_section"], witness["source_concern"])
                == ("behavior_contract", "outputs")}
        if not source["material_producer_records"]:
            source.pop("material_producer_records")
    digest = sha256(
        json.dumps(source, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()
    identity = "recipe-collection-v17:" + ("required:" if required_recipe else "optional:") + ("runtime:" if runtime_only else "mixed:") + digest
    saved = (progress or {}).get(identity)
    if saved is None:
        from .fixed_template_generation import generate_fixed_template_value
        from .token_budgeted_text import token_budgeted_array, token_budgeted_text

        # A sparse list of actual directed conversions, not a boolean scan of
        # every possible output followed by a forced nonempty ingredient list.
        # A missing item may be declared directly at the port that uses it.
        item_id = {"type": "string", "pattern": r"^[a-z][a-z0-9_]{1,63}$", "maxLength": 64}
        new_item = {"type": "object", "properties": {
            "new_item_id": item_id,
            "role": token_budgeted_text(),
        }, "required": ["new_item_id", "role"], "additionalProperties": False}
        existing = [item["id"] for item in item_rows]
        vanilla_ref = token_budgeted_text(
            {"type": "string", "pattern": r"^minecraft:[a-z0-9_./-]+$"},
            allow_pattern=True)
        item_ref = {"anyOf": [
            *([{"type": "string", "enum": existing}] if existing else []),
            vanilla_ref, new_item,
        ]}

        def recipe_shape(owner, kind, ingredients):
            fields = {"execution_owner": {"const": owner}, "kind": {"const": kind},
                      "result": item_ref, "ingredients": ingredients,
                      "runtime_details": (token_budgeted_text({"type": "string"})
                                          if owner == "runtime_action" else {"const": ""})}
            return {"type": "object", "properties": fields,
                    "required": list(fields), "additionalProperties": False}

        variants = [recipe_shape("runtime_action", kind,
                    token_budgeted_array(item_ref, min_items=1))
                    for kind in ("crafting_recipe", "smelting_recipe")]
        if not runtime_only:
            # These are native Minecraft shapeless/furnace format limits,
            # not an arbitrary limit on custom gameplay or collection size.
            variants.extend(recipe_shape("vanilla_recipe", kind,
                {"type": "array", "items": item_ref, "minItems": 1, "maxItems": limit})
                for kind, limit in (("crafting_recipe", 9), ("smelting_recipe", 1)))
        schema = {"type": "object", "properties": {
            "recipes": token_budgeted_array({"anyOf": variants},
                                            min_items=1 if required_recipe else 0),
        }, "required": ["recipes"], "additionalProperties": False}
        saved = generate_fixed_template_value(
            router, "planner", (
                {"role": "system", "content": (
                    "Author the actual sparse ingredient-to-result conversions belonging "
                    "to this exact resource and its execution behavior. Identify each "
                    "real result and only its required ingredients together. This resource "
                    "owns only the conversions described by exact_source_record; other "
                    "execution behaviors are contextual, not additional recipe requests. "
                    "Use the supplied same-owner registry definitions as the authority for "
                    "the identities, ingredient quantities, and results of this resource. "
                    "Do not create an alternative collection when those definitions already "
                    "specify one. Preserve every quantity as repetitions of its item port; "
                    "runtime_details supplements the table, not a second quantity authority. Never "
                    "convert the whole item catalogue into a recipe. Repeat an ingredient "
                    "only for a real required quantity. Existing items are selected by "
                    "their exact ID, including registered blocks which already have a BlockItem. "
                    "For actual built-in Minecraft items use their existing minecraft: namespace "
                    "identifier, never create a mod copy. Only if a genuinely new mod item "
                    "is required and absent, declare its new_item_id and role at that port. "
                    "Reuse the same identity for the same item. Do not "
                    "substitute seeds, generic item categories, or unrelated dishes "
                    "for a specifically required item. Avoid duplicate conversions. "
                    "Use vanilla_recipe only for an independently usable ordinary "
                    "native shapeless recipe or furnace recipe. Guarded or action-owned "
                    "conversions are runtime_action. For runtime_details, return empty "
                    "only if the source's entire data record can be represented by a "
                    "simple ingredients/result table; otherwise preserve the additional "
                    "data fields, concrete values and contextual distinctions required "
                    "by this conversion (such as grouping, conditions, output metadata "
                    "or quantities). A custom registry must not be replaced by a native "
                    "recipe or a stripped-down table. "
                    + ("This exact resource has already been admitted as a material-transfer "
                       "owner. Materialize its actual mappings; do not reclassify it as data-only. "
                       "At least one complete conversion is required."
                       if required_recipe else
                       "Return no rows if there is no actual conversion in this source.")),
                },
                {"role": "user", "content": json.dumps(source, ensure_ascii=False,
                                                        separators=(",", ":"))},
            ), response_schema=schema, enable_tools=False,
            description="Author source-owned sparse item conversions",
        )
    if not isinstance(saved, Mapping) or set(saved) != {"recipes"}:
        raise ValueError("SOURCE_RECIPE_COLLECTION_RESPONSE_INVALID")
    authored = saved["recipes"]
    if not isinstance(authored, list) or (required_recipe and not authored):
        raise ValueError("SOURCE_RECIPE_COLLECTION_CARDINALITY_INVALID")
    # The typed source role is decided before item_port() can publish a
    # new Item for a logical record or debit a nonconsumed world host.
    for candidate in authored:
        if not isinstance(candidate, Mapping) or set(candidate) != {
                "kind", "execution_owner", "ingredients", "result", "runtime_details"}:
            raise ValueError("SOURCE_RECIPE_COLLECTION_ROW_INVALID")
        if (not isinstance(candidate["ingredients"], list) or not candidate["ingredients"]
                or candidate["execution_owner"] not in (
                    {"runtime_action"} if runtime_only else {"vanilla_recipe", "runtime_action"})
                or candidate["kind"] not in {"crafting_recipe", "smelting_recipe"}
                or not isinstance(candidate["runtime_details"], str)):
            raise ValueError("SOURCE_RECIPE_COLLECTION_FORMAT_INVALID")
    from .conversion_material_admission import (
        admit_runtime_material_rows, verify_changed_material_ports,
    )
    authored = admit_runtime_material_rows(
        router, source, authored, progress=progress, checkpoint=checkpoint,
        require_resource_authority=require_resource_authority, resource_role=resource_role)
    if required_recipe and not authored:
        raise ValueError("SOURCE_RECIPE_REQUIRED_MATERIAL_TRANSFER_MISSING")
    pending_items = {}
    allowed = {item["id"] for item in item_rows}

    def item_port(ref):
        if isinstance(ref, str) and (ref in allowed or _VANILLA_ITEM_ID.fullmatch(ref)):
            return ref
        if not isinstance(ref, Mapping) or set(ref) != {"new_item_id", "role"}:
            raise ValueError("SOURCE_RECIPE_ITEM_PORT_INVALID")
        name, role = ref["new_item_id"], ref["role"]
        if (not isinstance(name, str) or re.fullmatch(r"[a-z][a-z0-9_]{1,63}", name) is None
                or not isinstance(role, str) or not role.strip()):
            raise ValueError("SOURCE_RECIPE_NEW_ITEM_INVALID")
        if name in entities and entities[name].get("kind") in _RECIPE_ITEM_KINDS:
            return name
        if name in entities:
            # The proposal explicitly declares a new Item, not a reference to
            # the existing non-item identity. Allocate a stable distinct ID.
            stem = name
            index = 0
            while name in entities:
                index += 1
                name = canonical_spec_id(stem + "_item_" + str(index))
                if name in entities and entities[name].get("kind") in _RECIPE_ITEM_KINDS:
                    return name
        node = pending_items.setdefault(name, {
            "entity_id": name, "kind": "item", "role": role,
            "requirement_refs": [str(row["source_requirement_id"])],
            "source_clauses": [original_requirement], "implementation_obligations": [],
        })
        if role not in node["implementation_obligations"]:
            node["implementation_obligations"].append(role)
        return name

    proposed = []
    for candidate in authored:
        if not isinstance(candidate, Mapping) or set(candidate) != {
                "kind", "execution_owner", "ingredients", "result", "runtime_details"}:
            raise ValueError("SOURCE_RECIPE_COLLECTION_ROW_INVALID")
        owner, kind = candidate["execution_owner"], candidate["kind"]
        raw_ingredients, details = candidate["ingredients"], candidate["runtime_details"]
        if (owner not in ({"runtime_action"} if runtime_only else {"vanilla_recipe", "runtime_action"})
                or kind not in {"crafting_recipe", "smelting_recipe"}
                or not isinstance(details, str)
                or not isinstance(raw_ingredients, list) or not raw_ingredients
                or (owner == "vanilla_recipe" and (details or len(raw_ingredients) >
                    (1 if kind == "smelting_recipe" else 9)))):
            raise ValueError("SOURCE_RECIPE_COLLECTION_FORMAT_INVALID")
        output = item_port(candidate["result"])
        ingredients = [item_port(ref) for ref in raw_ingredients]
        proposed.append((owner, kind, ingredients, output, details))

    # Material identity is settled BEFORE graph/registry IDs and recipe
    # hashes are frozen. Existing-item reuse is not a string-similarity
    # heuristic: a closed semantic decision selects an actual catalogue ID.
    from .recipe_item_identity import reconcile_recipe_item_identities
    aliases, refinements = reconcile_recipe_item_identities(
        router, row, source, entities, pending_items, proposed,
        progress=progress, checkpoint=checkpoint,
    )
    # Bind all material identities before freezing their conversion edges.
    resolved = [(owner, kind, [aliases.get(item, item) for item in ingredients],
                 aliases.get(output, output), details)
                for owner, kind, ingredients, output, details in proposed]
    catalogue = {**entities, **{name: item for name, item in pending_items.items()
                                if name not in aliases}}
    resolved, _repairs = _repair_conversion_inputs(
        router, row, original_requirement, catalogue, resolved,
        registry_records=registry_records, execution_behaviors=execution_behaviors,
        progress=progress, checkpoint=checkpoint)
    # Alias reconciliation and constructive reachability are not semantic
    # authority to debit a different material. The final catalogue is supplied
    # for just those rows changed after their initial material admission.
    if execution_behaviors or registry_records:
        final_source = {**source, "materialized_item_targets": [
            {"id": name, **dict(item)} for name, item in sorted(catalogue.items())
            if item.get("kind") in _RECIPE_ITEM_KINDS]}
        verify_changed_material_ports(router, final_source, proposed, resolved,
                                      progress=progress, checkpoint=checkpoint)
    recipes = []
    signatures = set()
    for owner, kind, ingredients, output, details in resolved:
        # Native shapeless ingredients are unordered; retain custom action
        # order and metadata because it may distinguish real alternatives.
        signature = (owner, kind, tuple(sorted(ingredients) if owner == "vanilla_recipe"
                                       or not details else ingredients), output, details.strip())
        if signature in signatures:
            continue
        signatures.add(signature)
        suffix = sha256(json.dumps(signature, ensure_ascii=False).encode()).hexdigest()[:16]
        name = canonical_spec_id(output + "_" + suffix)
        recipes.append({"recipe_id": name, "kind": kind, "execution_owner": owner,
                        "ingredients": ingredients, "result": output,
                        "runtime_details": details.strip()})

    # Publish newly declared item owners before the normal property/registry
    # compiler freezes its entity catalogue. This is design authoring, not a
    # claim that the runtime code for these items has already been verified.
    if pending_items:
        if not isinstance(entities, MutableMapping):
            raise TypeError("SOURCE_RECIPE_ITEM_CATALOGUE_READONLY")
        entities.update(refinements)
        entities.update({name: node for name, node in pending_items.items()
                         if name not in aliases})
    fully_native = bool(recipes) and owns_record and all(
        recipe["execution_owner"] == "vanilla_recipe" for recipe in recipes)
    result = []
    for recipe in recipes:
        name, kind, ingredients, output = (
            recipe["recipe_id"], recipe["kind"],
            recipe["ingredients"], recipe["result"],
        )
        if recipe["execution_owner"] == "runtime_action":
            if runtime_conversions is not None:
                # Retain the actual item IDs for the runtime producer. Do not
                # make a vanilla recipe, and do not discharge the action.
                runtime_conversions.setdefault(str(source_record_index), []).append({
                    "recipe_id": name, "ingredients": list(ingredients), "result": output,
                    "runtime_details": recipe["runtime_details"],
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
            "recipe_collection_result": output,
            "recipe_collection_links": [
                *[{"relation_type": "consumes",
                   "source_id": entity_id, "target_id": target}
                  for target in dict.fromkeys(ingredients) if target in entities],
                *([{"relation_type": "produces",
                    "source_id": entity_id, "target_id": output}] if output in entities else []),
            ],
        })
    if (progress or {}).get(identity) is None:
        payload = saved
        if checkpoint is not None:
            checkpoint(identity, payload)
        elif isinstance(progress, dict):
            progress[identity] = payload
    return result


def _base_runtime_conversion_record(row, index, design):
    """Transfer the already authored, original-row-bound conversion table.

    This augments a production input, not the approved original worksheet.
    The original record stays routed to the actual runtime action.
    """
    conversions = design.get("_runtime_item_conversions", {}).get(str(index))
    if not conversions:
        return row
    source_hash = sha256(data_resource_source_json(row).encode("utf-8")).hexdigest()
    allowed = {item.get("entity_id") for item in design.get("_content_entities", ())
               if isinstance(item, Mapping) and item.get("kind") in _RECIPE_ITEM_KINDS}
    mod_id = design.get("_mod_id")
    if mod_id is not None and (not isinstance(mod_id, str) or not re.fullmatch(r"[a-z0-9_.-]+", mod_id)):
        raise ValueError("RUNTIME_CONVERSION_MOD_ID_INVALID")
    def valid_item(item):
        return isinstance(item, str) and (item in allowed or _VANILLA_ITEM_ID.fullmatch(item))
    def registry_id(item):
        return f"{mod_id}:{item}" if mod_id and item in allowed else item
    values = {}
    details = {}
    for conversion in conversions:
        if (conversion.get("source_record_sha256") != source_hash
                or conversion.get("source_requirement_id") != row.get("source_requirement_id")
                or not conversion.get("ingredients")
                or not all(valid_item(item) for item in conversion["ingredients"])
                or not valid_item(conversion.get("result"))
                or conversion["recipe_id"] in values):
            raise ValueError("RUNTIME_CONVERSION_SOURCE_OWNER_DRIFT")
        values[conversion["recipe_id"]] = {
            "ingredients": [registry_id(item) for item in conversion["ingredients"]],
            "result": registry_id(conversion["result"]),
        }
        if conversion.get("runtime_details"):
            details[conversion["recipe_id"]] = conversion["runtime_details"]
    return {**row, "runtime_conversion_table": values,
            **({"runtime_conversion_table_complete": False,
                "runtime_conversion_details": details} if details else {})}


def runtime_conversion_record(row, index, design):
    record = _base_runtime_conversion_record(row, index, design)
    from .runtime_conversion_authority import materialized_record
    return materialized_record(record, index, design)


def repair_saved_runtime_conversions(router, plan):
    """Repair only unreachable saved runtime conversion ports.

    Saved typed proposals bypass content graph authoring. Reuse the same
    constructive graph compiler before lowering them, keeping existing item
    registrations and the stable recipe identities used by saved consumers.
    """
    from dataclasses import replace
    from copy import deepcopy
    from .conversion_dependencies import material_frontier

    tables = plan.content_design.get("_runtime_item_conversions", {})
    if not tables:
        return plan
    spec = plan.structured_sections.get("resources_and_ui", {}).get("specification", {})
    resources = spec.get("data_resources", ())
    catalogue = {item["entity_id"]: item
                 for item in plan.content_design.get("_content_entities", ())
                 if item.get("kind") in _RECIPE_ITEM_KINDS}
    requirements = {item["requirement_id"]: item for item in plan.request_scope.get("requirements", ())}
    updated = deepcopy(tables)
    changes = []
    for key, table in tables.items():
        index = int(key)
        if not 0 <= index < len(resources):
            raise ValueError("RUNTIME_CONVERSION_SOURCE_RECORD_UNAVAILABLE")
        record = resources[index]
        # Validate the exact original owner and every existing port before
        # making any new material decision.
        _base_runtime_conversion_record(record, index, plan.content_design)
        resolved = [("runtime_action", "crafting_recipe", list(item["ingredients"]),
                     item["result"], item.get("runtime_details", ""))
                    for item in table]
        roots = set(catalogue) - {row[3] for row in resolved}
        available, pending = material_frontier(resolved, roots)
        if not any(resolved[i][3] not in available for i in pending):
            continue
        req = requirements[record["source_requirement_id"]]
        source = req.get("statement") or req.get("source_span", {}).get("text")
        registry = [item for item in spec.get("registries", ())
                    if item.get("source_requirement_id") == req["requirement_id"]]
        behavior = [item for item in plan.request_scope.get("behavior_requirements", ())
                    if item.get("requirement_id") == req["requirement_id"]]
        fixed, repairs = _repair_conversion_inputs(
            router, record, source, catalogue, resolved,
            registry_records=registry, execution_behaviors=behavior)
        for repair in repairs:
            ordinal = repair["index"]
            updated[key][ordinal]["ingredients"] = fixed[ordinal][2]
            changes.append({"record_ref": "resources_and_ui.data_resources[" + key + "]",
                            "recipe_id": table[ordinal]["recipe_id"], **repair})
    if not changes:
        return plan
    content = {**plan.content_design, "_runtime_item_conversions": updated,
               "_runtime_conversion_repairs": [
                   *plan.content_design.get("_runtime_conversion_repairs", ()), *changes]}
    return replace(plan, content_design=content)
