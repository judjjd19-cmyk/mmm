"""Bind concrete material input identities to original acquisition sources.

Registration is not acquisition. A port's producer and its consumer can
belong to different requirements, but must use the same registered item.
"""
from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Mapping
from copy import deepcopy

KEY = "_material_source_ports"
SCHEMA = "mmm/material-source-ports-v1"
CONCERNS = {
    ("behavior_contract", "outputs"),
    ("behavior_contract", "success_postconditions"),
    ("resources_and_ui", "interactions"),
    ("algorithm", "atomic_mutations"),
    ("integration", "entry_points"),
}
ORIGINS = ("inventory_grant", "native_loot", "other_source", "explicit_supply")


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def producer_records(records, requirements):
    result = {}
    for row in records:
        if not isinstance(row, Mapping):
            continue
        owner, record = row.get("requirement_id"), row.get("record")
        if (owner not in requirements or not isinstance(record, Mapping)
                or record.get("source_requirement_id") != owner
                or (row.get("source_section"), row.get("source_concern")) not in CONCERNS):
            continue
        witness = {"requirement_id": owner, "source_section": row["source_section"],
                   "source_concern": row["source_concern"], "record": deepcopy(dict(record))}
        result.setdefault("s" + digest(witness)[:20], witness)
    return result


def material_uses(entities, conversions):
    roots = defaultdict(set)
    outputs = set()
    for rows in conversions.values():
        for row in rows:
            outputs.add(row["result"])
            for item in row["ingredients"]:
                if item in entities and entities[item].get("kind") in {"item", "block"}:
                    roots[item].add(row["source_requirement_id"])
    for node in entities.values():
        if node.get("kind") not in {"crafting_recipe", "smelting_recipe"} or "recipe_collection_result" not in node:
            continue
        outputs.add(node["recipe_collection_result"])
        for item in node["recipe_collection_ingredients"]:
            if item in entities and entities[item].get("kind") in {"item", "block"}:
                roots[item].update(node["requirement_refs"])
    # Intermediate conversions own separate producers. This is NOT a proof
    # that their cycles are reachable or that registered roots are obtainable.
    return {name: sorted(consumers) for name, consumers in sorted(roots.items())
            if name not in outputs and consumers}


def apply_source_choices(entities, uses, sources, choices, requirements):
    if set(choices) != set(uses):
        raise ValueError("MATERIAL_SOURCE_PORT_COVERAGE")
    refined, ledger = {}, {}
    for item, consumers in uses.items():
        if (item not in entities or entities[item].get("kind") not in {"item", "block"}
                or not set(consumers) <= requirements.keys()):
            raise ValueError("MATERIAL_SOURCE_PORT_IDENTITY")
        node = deepcopy(entities[item])
        selected = choices[item]
        receipt = {"schema": SCHEMA, "item_id": item, "consumer_requirements": list(consumers)}
        node["requirement_refs"] = list(dict.fromkeys([*node.get("requirement_refs", ()), *consumers]))
        if selected == "unresolved":
            receipt["origin"] = "unresolved"
        else:
            origin, separator, ref = selected.partition(":")
            if not separator or origin not in ORIGINS or ref not in sources:
                raise ValueError("MATERIAL_SOURCE_PORT_CHOICE")
            witness = sources[ref]
            owner = witness["requirement_id"]
            if owner not in requirements or witness["record"].get("source_requirement_id") != owner:
                raise ValueError("MATERIAL_SOURCE_PORT_OWNER")
            receipt.update(origin=origin, producer_requirement=owner, witness_ref=ref,
                           witness=deepcopy(witness))
            node["requirement_refs"] = list(dict.fromkeys([*node["requirement_refs"], owner]))
            node["source_clauses"] = list(dict.fromkeys([*node.get("source_clauses", ()), requirements[owner]]))
            obligation = ("Reuse the exact registered material " + item
                          + " in the acquisition owned by " + owner
                          + " (source " + ref + ").")
            node["implementation_obligations"] = list(dict.fromkeys(
                [*node.get("implementation_obligations", ()), obligation]))
        receipt["source_sha256"] = digest(receipt)
        refined[item], ledger[item] = node, receipt
    return refined, ledger


def bind_material_source_ports(router, entities, conversions, requirements, sources, *,
                               progress=None, checkpoint=None):
    uses = material_uses(entities, conversions)
    if not uses or not sources or not callable(getattr(router, "generate_text", None)):
        return {}
    from .fixed_template_generation import generate_fixed_template_value
    from .content_relation_adjudication import _relation_page_requires_split
    from jsonschema import Draft202012Validator
    # Keep transport choices short. The actual witness ID remains a
    # host-owned digest and never has to be reproduced by a small model.
    aliases = {str(i): ref for i, ref in enumerate(sources)}
    codes = {"unresolved": "unresolved", **{
        str(k) + "_" + short: origin + ":" + ref
        for short, ref in aliases.items() for k, origin in enumerate(ORIGINS)}}
    choices = list(codes)

    def select(names):
        fields = {name: {"type": "string", "enum": choices} for name in names}
        schema = {"type": "object", "properties": fields, "required": names,
                  "additionalProperties": False}
        context = {"material_ports": {name: {
            "item": entities[name], "consumer_requirements": uses[name]} for name in names},
                   "original_source_records": {short: sources[ref] for short, ref in aliases.items()},
                   "origin_codes": {str(i): origin for i, origin in enumerate(ORIGINS)}}
        if len(names) > 1 and _relation_page_requires_split(router, names, context, schema):
            mid = len(names) // 2
            return {**select(names[:mid]), **select(names[mid:])}
        key = "material-source-ports-v2:" + digest([context, schema])
        saved = (progress or {}).get(key)
        if saved is None:
            saved = generate_fixed_template_value(router, "planner", (
                {"role": "system", "content": (
                    "Bind each exact consumed physical item to an actual acquisition record. "
                    "The consumer registering an item does not prove acquisition. Another source "
                    "requirement may produce precisely the same item. inventory_grant is an "
                    "actual player inventory output; native_loot requires an explicitly "
                    "destructive native loot source; other_source requires another actual "
                    "acquisition; explicit_supply requires an explicitly supplied item. "
                    "A consumed input, placed host, eligibility rule, logical key, descriptor "
                    "or unrelated output is not an acquisition. Choose unresolved if no "
                    "original record supports this item. The enum value combines the "
                    "origin code and source record key; unresolved has no source. "
                    "Never invent IDs, counts or loot.")},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ), response_schema=schema, enable_tools=False,
                description="Bind exact consumed materials to original source producers")
            Draft202012Validator(schema).validate(saved)
            if checkpoint is not None:
                checkpoint(key, deepcopy(saved))
            elif isinstance(progress, dict):
                progress[key] = deepcopy(saved)
        Draft202012Validator(schema).validate(saved)
        return {item: codes[value] for item, value in saved.items()}

    refined, ledger = apply_source_choices(entities, uses, sources, select(list(uses)), requirements)
    entities.update(refined)
    return ledger


def checked_material_source_ports(design):
    rows = design.get(KEY, {})
    if not isinstance(rows, Mapping):
        raise ValueError("MATERIAL_SOURCE_PORT_LEDGER_INVALID")
    if not rows:
        return {}
    entities = {e["entity_id"]: e for e in design.get("_content_entities", ())}
    uses = material_uses(entities, design.get("_runtime_item_conversions", {}))
    if set(rows) != set(uses):
        raise ValueError("MATERIAL_SOURCE_PORT_LEDGER_INCOMPLETE")
    for item, receipt in rows.items():
        if not isinstance(receipt, Mapping):
            raise ValueError("MATERIAL_SOURCE_PORT_RECEIPT")
        current = {k: v for k, v in receipt.items() if k != "source_sha256"}
        if (receipt.get("schema") != SCHEMA or receipt.get("item_id") != item
                or uses[item] != receipt.get("consumer_requirements")
                or receipt.get("source_sha256") != digest(current)):
            raise ValueError("MATERIAL_SOURCE_PORT_DRIFT")
        refs = set(entities[item].get("requirement_refs", ()))
        if not set(uses[item]) <= refs:
            raise ValueError("MATERIAL_SOURCE_PORT_CONSUMER_DRIFT")
        if receipt.get("origin") == "unresolved":
            if set(current) != {"schema", "item_id", "consumer_requirements", "origin"}:
                raise ValueError("MATERIAL_SOURCE_PORT_UNRESOLVED_DRIFT")
            continue
        witness, owner = receipt.get("witness"), receipt.get("producer_requirement")
        if (receipt.get("origin") not in ORIGINS or owner not in refs
                or not isinstance(witness, Mapping) or witness.get("requirement_id") != owner
                or witness.get("record", {}).get("source_requirement_id") != owner
                or receipt.get("witness_ref") != "s" + digest(witness)[:20]):
            raise ValueError("MATERIAL_SOURCE_PORT_PRODUCER_DRIFT")
    return rows


def producer_ports_by_requirement(design):
    result = defaultdict(list)
    for item, receipt in checked_material_source_ports(design).items():
        owner = receipt.get("producer_requirement")
        if owner is not None:
            result[owner].append({"item_id": item, "origin": receipt["origin"],
                                  "witness": receipt["witness"],
                                  "consumer_requirements": receipt["consumer_requirements"]})
    return dict(result)
