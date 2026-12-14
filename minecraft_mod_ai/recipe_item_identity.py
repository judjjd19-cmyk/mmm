"""Resolve recipe item ports against source-owned material identities before lowering."""
from __future__ import annotations

import json
import re
from collections import Counter
from copy import deepcopy
from hashlib import sha256


def _declared_id(identity, source):
    # Only exact identifiers in the original source/definition rows protect
    # a registry identity. Generated role descriptions are not declarations.
    pattern = r"(?<![a-zA-Z0-9_])" + re.escape(identity) + r"(?![a-zA-Z0-9_])"
    return bool(re.search(pattern, json.dumps({
        "requirement": source.get("original_requirement"),
        "record": source.get("exact_source_record"),
        "registry": source.get("source_registry_definitions"),
    }, ensure_ascii=False)))


def identity_candidates(row, source, entities, pending):
    owner = row.get("source_requirement_id")
    result = {}
    for name, node in pending.items():
        if not owner or _declared_id(name, source):
            continue
        candidates = sorted(
            target for target, existing in entities.items()
            if existing.get("kind") == node.get("kind") == "item"
            and (owner in existing.get("requirement_refs", ())
                 or set(existing.get("requirement_refs", ())) & {
                     record["requirement_id"] for record in source.get("material_producer_records", {}).values()})
            and target != name
        )
        if candidates:
            result[name] = candidates
    return result


def apply_identity_choices(candidates, choices, entities, pending):
    """Apply only one-to-one, closed, same-item refinements; preserve all duties."""
    if set(choices) != set(candidates):
        raise ValueError("RECIPE_IDENTITY_CHOICE_COVERAGE")
    aliases = {}
    for name, selected in choices.items():
        if selected == "distinct":
            continue
        if not isinstance(selected, str) or not selected.startswith("reuse:"):
            raise ValueError("RECIPE_IDENTITY_CHOICE_INVALID")
        target = selected.removeprefix("reuse:")
        if target not in candidates[name]:
            raise ValueError("RECIPE_IDENTITY_TARGET_INVALID")
        aliases[name] = target
    # Multiple concrete variants claiming one abstract item are ambiguous.
    # Preserve them rather than accidentally collapsing distinct variants.
    counts = Counter(aliases.values())
    aliases = {name: target for name, target in aliases.items() if counts[target] == 1}
    refined = {}
    for name, target in aliases.items():
        original, incoming = entities[target], pending[name]
        merged = deepcopy(original)
        for field in ("requirement_refs", "source_clauses", "implementation_obligations"):
            merged[field] = list(dict.fromkeys([*original.get(field, ()),
                                               *incoming.get(field, ())]))
        refined[target] = merged
    return aliases, refined


def reconcile_recipe_item_identities(router, row, source, entities, pending,
                                     proposed, *, progress=None, checkpoint=None):
    candidates = identity_candidates(row, source, entities, pending)
    if not candidates:
        return {}, {}
    from .fixed_template_generation import generate_fixed_template_value
    from .execution_contract_policy import PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING
    from .model_output_atomicity_contract import effective_structured_output_token_ceiling
    from jsonschema import Draft202012Validator

    def schema_for(names):
        fields = {name: {"type": "string", "enum": ["distinct", *(
            "reuse:" + target for target in candidates[name])]} for name in names}
        return {"type": "object", "properties": fields, "required": list(fields),
                "additionalProperties": False}

    def bind(names):
        schema = schema_for(names)
        # Closed pages are split using the actual schema budget, not a
        # guessed fixed number of items. Never silently drop a port.
        if len(names) > 1 and effective_structured_output_token_ceiling(
                schema, absolute_ceiling=None) > PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING:
            mid = len(names) // 2
            return {**bind(names[:mid]), **bind(names[mid:])}
        ceiling = effective_structured_output_token_ceiling(schema)
        relevant = {target for name in names for target in candidates[name]}
        context = {
            "original_requirement": source.get("original_requirement"),
            "exact_source_record": source.get("exact_source_record"),
            "source_registry_definitions": source.get("source_registry_definitions"),
            "material_producer_records": source.get("material_producer_records", {}),
            "existing_items": {target: entities[target] for target in sorted(relevant)},
            "new_ports": {name: pending[name] for name in names},
            "proposed_conversions": [entry for entry in proposed
                                     if entry[3] in names or set(entry[2]) & set(names)],
        }
        key = "recipe-material-identities-v2:" + sha256(json.dumps(
            [context, schema], ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
        decision = (progress or {}).get(key)
        if decision is None:
            decision = generate_fixed_template_value(
                router, "planner", (
                    {"role": "system", "content": (
                        "Resolve each newly proposed concrete recipe item port against the "
                        "existing physical item catalogue. Select reuse:ID ONLY when that "
                        "same physical item is already represented by ID, including an "
                        "independent source producer or earlier description of this exact "
                        "single variant. Do not duplicate an item because the consumer "
                        "belongs to a different requirement. A family "
                        "with several distinct variants, different materials, different "
                        "outputs, or uncertainty must remain distinct. An ingredient is "
                        "not interchangeable with a result. Do not merge merely similar "
                        "names, shared categories or roles. Use the registry declarations "
                        "and actual conversion ports, not guessed IDs. Return one decision "
                        "for every host-named port.")},
                    {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
                ), response_schema=schema, enable_tools=False,
                description="Bind concrete recipe ports to existing item identities",
                output_token_ceiling=ceiling,
            )
            Draft202012Validator(schema).validate(decision)
            if checkpoint is not None:
                checkpoint(key, decision)
            elif isinstance(progress, dict):
                progress[key] = decision
        Draft202012Validator(schema).validate(decision)
        return decision

    return apply_identity_choices(candidates, bind(list(candidates)), entities, pending)
