"""Host-owned design record execution with no model-controlled continuation loops."""
from __future__ import annotations

import json
from typing import Any

from jsonschema import Draft202012Validator

from .bounded_record_template import run_bounded_record_template
from .content_design_contract import relation_type_supported_for_content_pair
from .content_relation_projection import relation_result_metadata
from .content_domain_records import _normalize_content_domain_records
from .fixed_template_generation import generate_fixed_template_value
from .model_output_atomicity_contract import effective_structured_output_token_ceiling
from .parallel_model_tasks import deterministic_model_map, serialized_callback
from .single_record_template import run_single_record_template
from .task_template_catalog import load_record_template
from .task_template_input import task_binding, task_context
from .template_errors import TemplateBlocked

_EXACT_SINGLE = frozenset({"design/content_capability"})


def _evidence_refs(context: dict[str, Any], allowed_refs) -> list[str]:
    allowed = {str(ref) for ref in allowed_refs}
    refs: list[str] = []
    for key in ("source_evidence_id", "evidence_ref", "shard_id"):
        value = context.get(key)
        if isinstance(value, str) and value in allowed and value not in refs:
            refs.append(value)
    evidence = context.get("evidence")
    values = [evidence] if isinstance(evidence, str) else evidence
    if isinstance(values, (list, tuple, set)):
        for value in values:
            if isinstance(value, str) and value in allowed and value not in refs:
                refs.append(value)
    return refs


def _record_key(record: dict[str, Any]) -> str:
    return json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _batched_decision_values(router, template, normalized, selected_slots, progress, checkpoint):
    """Fill every chosen slot in bounded schema-closed pages, without dropping slots.

    An earlier implementation called the model once for EACH decision field.
    Pages share a single model request for several independent decisions, while
    still binding every output key to a host-selected slot.
    """
    value_schema = template["record_schema"]["properties"]["value"]
    if not isinstance(value_schema, dict):
        raise TemplateBlocked("TEMPLATE_DECISION_VALUE_SCHEMA_INVALID")
    output = []
    # The model's schema transport expands each maximum-length string. Fixed
    # 8-slot pages can exceed the global output limit even for short values.
    # Greedily fit every original slot into an admissible bounded page.
    from .execution_contract_policy import PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING
    offset = 0
    while offset < len(selected_slots):
        size = 1
        page = tuple(selected_slots[offset:offset + size])
        schema = {"type": "object", "additionalProperties": False,
                  "properties": {slot: dict(value_schema) for slot in page},
                  "required": list(page)}
        # Fail honestly if one field cannot be represented at all.
        effective_structured_output_token_ceiling(schema)
        while size < min(8, len(selected_slots) - offset):
            candidate = tuple(selected_slots[offset:offset + size + 1])
            projected = {"type": "object", "additionalProperties": False,
                         "properties": {slot: dict(value_schema) for slot in candidate},
                         "required": list(candidate)}
            if effective_structured_output_token_ceiling(projected, absolute_ceiling=None) > PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING:
                break
            size += 1
            page, schema = candidate, projected
        binding = "decision-values-page-v1:" + task_binding(
            template, {**normalized, "allowed_slots": list(page)}, (),
        )
        value = (progress or {}).get(binding)
        if value is None:
            value = generate_fixed_template_value(
                router, "planner",
                (
                    {"role": "system", "content": (
                        "Fill exactly one concise value for each host-owned design slot. "
                        "Return all and only the JSON fields named by the schema; "
                        "do not invent, skip, or combine requirements. Use the original "
                        "user requirements as authoritative evidence."
                    )},
                    {"role": "user", "content": json.dumps(
                        {"context": normalized, "requested_slots": list(page)},
                        ensure_ascii=False,
                    )},
                ),
                response_schema=schema,
                enable_tools=False,
                description="Author bounded independent design decision values.",
                output_token_ceiling=effective_structured_output_token_ceiling(schema),
            )
            Draft202012Validator(schema).validate(value)
            if checkpoint is not None:
                checkpoint(binding, dict(value))
        Draft202012Validator(schema).validate(value)
        output.extend({"slot_id": slot, "value": value[slot]} for slot in page)
        offset += len(page)
    return output


def _run_decisions(router, identifier, context, progress, checkpoint):
    """Author semantic decisions while the host owns the complete slot structure.

    The model never emits slot identifiers, arrays, or cardinality.  The host supplies
    one fixed boolean field per allowed slot in a single response object, then authors
    values only for the slots marked true.  This keeps identity, uniqueness, ordering,
    and termination deterministic without imposing an arbitrary candidate-count cap.
    """

    template = load_record_template(identifier)
    normalized = task_context(template, context)
    raw_allowed = normalized.get("allowed_slots")
    if not isinstance(raw_allowed, list):
        raise TemplateBlocked("TEMPLATE_DECISION_ALLOWED_SLOTS_REQUIRED")
    allowed_slots = list(
        dict.fromkeys(
            value
            for value in raw_allowed
            if isinstance(value, str) and value.strip()
        )
    )
    if not allowed_slots:
        return [], normalized

    safe_checkpoint = serialized_callback(checkpoint)
    applicability_schema = {
        "type": "object",
        "properties": {
            slot_id: {"type": "boolean"}
            for slot_id in allowed_slots
        },
        "required": list(allowed_slots),
        "additionalProperties": False,
    }
    binding_context = {
        **normalized,
        "allowed_slots": list(allowed_slots),
    }
    binding = (
        "decision-slot-applicability-v3:"
        + task_binding(template, binding_context, ())
    )
    saved = (progress or {}).get(binding)
    if saved is not None:
        if (
            not isinstance(saved, dict)
            or set(saved) != set(allowed_slots)
            or any(type(saved.get(slot_id)) is not bool for slot_id in allowed_slots)
        ):
            raise TemplateBlocked("TEMPLATE_DECISION_APPLICABILITY_SAVED_INVALID")
        applicability = {
            slot_id: bool(saved[slot_id])
            for slot_id in allowed_slots
        }
    else:
        applicability = generate_fixed_template_value(
            router,
            "planner",
            (
                {
                    "role": "system",
                    "content": (
                        "Decide applicability for every host-specified design slot. "
                        "Return exactly one boolean field for each supplied slot. "
                        "Do not author slot identifiers, counts, ordering, continuation "
                        "metadata, or decision values. The host owns all structure."
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(binding_context, ensure_ascii=False),
                },
            ),
            response_schema=applicability_schema,
            enable_tools=False,
            description="Decide applicability of host-owned design slots.",
            output_token_ceiling=effective_structured_output_token_ceiling(
                applicability_schema
            ),
        )
        if safe_checkpoint is not None:
            safe_checkpoint(binding, dict(applicability))

    selected_slots = [
        slot_id
        for slot_id in allowed_slots
        if applicability[slot_id] is True
    ]
    # Page medium and large independent slot sets; preserve legacy small
    # checkpoint handling for up to four selected slots.
    if len(selected_slots) > 4:
        return _batched_decision_values(
            router, template, normalized, selected_slots, progress, safe_checkpoint,
        ), normalized
    jobs = tuple(enumerate(selected_slots))

    def run_slot(job):
        index, slot_id = job
        record = run_single_record_template(
            router,
            identifier,
            context={
                **normalized,
                "allowed_slots": [slot_id],
                "record_index": index,
                "record_ordinal": index + 1,
                "record_count": len(selected_slots),
                "accepted_records": [],
            },
            progress=progress,
            checkpoint=safe_checkpoint,
        )
        if record.get("slot_id") != slot_id:
            raise TemplateBlocked(
                f"TEMPLATE_DECISION_SLOT_MISMATCH: expected {slot_id}, "
                f"received {record.get('slot_id')}"
            )
        return record

    records = deterministic_model_map(
        router,
        jobs,
        run_slot,
        role="planner",
        thread_name_prefix="design-decision-slot",
    )
    return records, normalized


def _run_properties(router, identifier, context, progress, checkpoint):
    template = load_record_template(identifier)
    normalized = task_context(template, context)
    allowed = normalized.get("allowed_properties")
    required = normalized.get("required_properties")
    allowed_set = {str(name) for name in allowed} if isinstance(allowed, list) else set()
    required_properties = (
        list(dict.fromkeys(str(name) for name in required))
        if isinstance(required, list)
        else []
    )
    unknown = [name for name in required_properties if name not in allowed_set]
    if unknown:
        raise TemplateBlocked(f"TEMPLATE_REQUIRED_PROPERTY_UNKNOWN: {unknown}")
    if not required_properties:
        return [], normalized

    # Independent host-owned properties are always grouped by their actual
    # structured-output schema capacity, regardless of whether there are two,
    # four, or forty. The previous <=4 branch spent one model call PER field,
    # duplicating the entire entity context without adding correctness.
    from .design_property_batching import batched_property_records
    return batched_property_records(
        router, template, normalized, required_properties, progress,
        serialized_callback(checkpoint),
    ), normalized


def _run_entities(router, identifier, context, progress, checkpoint):
    from .content_design_contract import PRIMARY_CONTENT_KINDS

    template = load_record_template(identifier)
    normalized = task_context(template, context)
    from .design_generation_schema import context_bound_record_schema
    from .token_budgeted_text import token_budgeted_array
    normalized.setdefault("allowed_content_kinds", list(PRIMARY_CONTENT_KINDS))
    minimum = normalized.get("minimum_entity_count", 0)
    if type(minimum) is not int or minimum < 0:
        raise TemplateBlocked("CONTENT_MINIMUM_ENTITY_COUNT_INVALID")
    item_schema = context_bound_record_schema(
        identifier, template["record_schema"], normalized)
    schema = {"type": "object", "properties": {
        "records": token_budgeted_array(item_schema, min_items=minimum),
    }, "required": ["records"], "additionalProperties": False}
    binding = "entity-set-v1:" + task_binding(template, normalized, ())
    saved = (progress or {}).get(binding)
    if saved is None:
        saved = generate_fixed_template_value(
            router, "planner", (
                {"role": "system", "content": (
                    "Return the complete list of concrete Minecraft content owners "
                    "actually needed by this exact source. Reuse an existing entity ID "
                    "and kind for the same registered content even when this source "
                    "adds different responsibilities. Do not create another item or "
                    "block for every algorithm step. Use distinct IDs for genuinely "
                    "different objects. An implementation-only step may need no new "
                    "content. Do not register built-in Minecraft items as mod items. "
                    "A block registration includes its inventory BlockItem. "
                    "Only the original source determines the list size. "
                    + "\n".join(str(rule) for rule in template.get("rules", ())))},
                {"role": "user", "content": json.dumps(normalized, ensure_ascii=False)},
            ), response_schema=schema, enable_tools=False,
            description="Author a complete set of content owners without a separate count request",
        )
    Draft202012Validator(schema).validate(saved)
    # Exact duplicates are harmless; the graph merges responsibilities on
    # shared entity IDs and keeps different kinds separate.
    result = list({_record_key(row): row for row in saved["records"]}.values())
    if checkpoint is not None and (progress or {}).get(binding) is None:
        checkpoint(binding, saved)
    return result, normalized


def _relation_vocabulary() -> tuple[str, ...]:
    template = load_record_template("design/content_relation")
    try:
        values = template["record_schema"]["properties"]["relation_type"]["enum"]
    except (KeyError, TypeError) as exc:
        raise TemplateBlocked("TEMPLATE_RELATION_SCHEMA_INVALID") from exc
    if not isinstance(values, list) or not values or any(
        not isinstance(value, str) for value in values
    ):
        raise TemplateBlocked("TEMPLATE_RELATION_SCHEMA_INVALID")
    if len(values) != len(set(values)):
        raise TemplateBlocked("TEMPLATE_RELATION_SCHEMA_DUPLICATE")
    return tuple(values)


def _relation_selector(
    router,
    template,
    normalized,
    *,
    selector_id: str,
    selector_context: dict[str, Any],
    response_schema: dict[str, Any],
    progress,
    checkpoint,
    instruction: str,
) -> dict[str, Any]:
    """Run one finite semantic selector whose cardinality is owned by the host."""

    validator = Draft202012Validator(response_schema)
    binding_context = {
        "selector_id": selector_id,
        "selector_context": selector_context,
        "response_schema": response_schema,
    }
    binding = "relation-selector-v1:" + task_binding(template, binding_context, ())
    saved = (progress or {}).get(binding)
    if saved is not None:
        validator.validate(saved)
        return dict(saved)

    # Ordinary proposals need the actual source requirements, but have no
    # transfer-witness enum. Sending every flattened clause a second time
    # costs a full prefill while contributing no selectable evidence IDs.
    # Keep the overall brief (which need not occur in the scoped requirements).
    # The original binding above is unchanged, so validated prior decisions
    # resume instead of forcing a new model call.
    prompt_context = selector_context
    if (selector_id.startswith("relation-sparse-v1:")
            and not selector_context.get("item_transfer_edges")):
        prompt_context = {**selector_context, "transfer_evidence": [
            row for row in selector_context["transfer_evidence"]
            if not row["requirement_id"]
        ]}

    value = generate_fixed_template_value(
        router,
        "planner",
        (
            {
                "role": "system",
                "content": (
                    instruction
                    + " The host owns endpoint identities and serialization. "
                    "Choose only identifiers present in the supplied candidate lists."
                ),
            },
            {
                "role": "user",
                "content": json.dumps(prompt_context, ensure_ascii=False),
            },
        ),
        response_schema=response_schema,
        enable_tools=False,
        description="Resolve one host-bounded content resource relation plan.",
        output_token_ceiling=effective_structured_output_token_ceiling(response_schema),
    )
    validator.validate(value)
    if checkpoint is not None:
        checkpoint(binding, dict(value))
    return dict(value)


def _select_distinct_relation_ids(
    router,
    template,
    normalized,
    *,
    selector_id: str,
    selector_context: dict[str, Any],
    candidate_ids: list[str],
    max_count: int,
    progress,
    checkpoint,
    noun: str,
) -> list[str]:
    """Select a host-bounded distinct subset without relying on JSON uniqueItems.

    llama.cpp's structured transport does not guarantee the uniqueItems keyword.
    Keep uniqueness structural instead: choose the subset cardinality once, then
    select each member from a shrinking enum that excludes prior selections.
    """

    if not candidate_ids:
        raise TemplateBlocked(
            f"TEMPLATE_RESOURCE_RELATION_TARGET_REQUIRED: {selector_id}: {noun}"
        )
    upper = min(max_count, len(candidate_ids))
    count_schema = {
        "type": "object",
        "properties": {
            "count": {
                "type": "integer",
                "enum": list(range(1, upper + 1)),
            },
        },
        "required": ["count"],
        "additionalProperties": False,
    }
    count_value = _relation_selector(
        router,
        template,
        normalized,
        selector_id=f"{selector_id}:count",
        selector_context={
            **selector_context,
            "candidate_ids": list(candidate_ids),
            "maximum_count": upper,
        },
        response_schema=count_schema,
        progress=progress,
        checkpoint=checkpoint,
        instruction=(
            f"Choose how many distinct {noun} identifiers are semantically required. "
            f"The host permits between one and {upper}."
        ),
    )

    remaining = list(candidate_ids)
    selected: list[str] = []
    for index in range(int(count_value["count"])):
        member_schema = {
            "type": "object",
            "properties": {
                "id": {
                    "type": "string",
                    "enum": list(remaining),
                },
            },
            "required": ["id"],
            "additionalProperties": False,
        }
        member_value = _relation_selector(
            router,
            template,
            normalized,
            selector_id=f"{selector_id}:member:{index}",
            selector_context={
                **selector_context,
                "selected_ids": list(selected),
                "candidate_ids": list(remaining),
                "member_index": index,
            },
            response_schema=member_schema,
            progress=progress,
            checkpoint=checkpoint,
            instruction=(
                f"Choose distinct {noun} identifier {index + 1}. "
                "Previously selected identifiers have been removed by the host."
            ),
        )
        chosen = member_value["id"]
        selected.append(chosen)
        remaining.remove(chosen)

    return selected


def _resource_source_relations(
    router,
    template,
    normalized,
    *,
    entity_kind_by_id: dict[str, str],
    entity_by_id: dict[str, dict[str, Any]],
    progress,
    checkpoint,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Resolve recipe/tag source graphs with source-level cardinality invariants."""

    item_ids = [
        entity_id
        for entity_id, kind in entity_kind_by_id.items()
        if kind in {"item", "block"}
    ]
    resource_kinds = {"crafting_recipe", "smelting_recipe", "registry_tag"}
    resource_sources = {
        entity_id
        for entity_id, kind in entity_kind_by_id.items()
        if kind in resource_kinds
    }
    # Collection authoring already bound these recipes to concrete items.
    records = list(normalized.get("source_owned_recipe_relations", ()))
    bound_recipe_ids = {edge["source_id"] for edge in records}
    bound_recipe_ids.update(normalized.get("source_owned_recipe_ids", ()))

    base_context = {
        "requirements": normalized.get("requirements", []),
        "design_contexts": normalized.get("design_contexts", []),
    }

    for source_id in normalized.get("entity_ids", []):
        if source_id not in resource_sources or source_id in bound_recipe_ids:
            continue
        source_kind = entity_kind_by_id[source_id]
        source_entity = entity_by_id[source_id]
        selector_base = {
            **base_context,
            "source_entity": source_entity,
        }

        if source_kind == "crafting_recipe":
            if not item_ids:
                raise TemplateBlocked(
                    f"TEMPLATE_RESOURCE_RELATION_TARGET_REQUIRED: {source_id}: item"
                )
            plan_schema = {
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "enum": ["shaped", "shapeless"],
                    },
                    "output_id": {
                        "type": "string",
                        "enum": list(item_ids),
                    },
                },
                "required": ["mode", "output_id"],
                "additionalProperties": False,
            }
            value = _relation_selector(
                router,
                template,
                normalized,
                selector_id=f"crafting:{source_id}:plan",
                selector_context={
                    **selector_base,
                    "candidate_item_ids": list(item_ids),
                },
                response_schema=plan_schema,
                progress=progress,
                checkpoint=checkpoint,
                instruction=(
                    "Resolve the crafting recipe mode and exactly one output item. "
                    "Ingredient cardinality and distinct endpoints are selected in "
                    "separate host-bounded steps."
                ),
            )
            input_ids = _select_distinct_relation_ids(
                router,
                template,
                normalized,
                selector_id=f"crafting:{source_id}:inputs",
                selector_context={
                    **selector_base,
                    "mode": value["mode"],
                    "output_id": value["output_id"],
                },
                candidate_ids=list(item_ids),
                max_count=9,
                progress=progress,
                checkpoint=checkpoint,
                noun="ingredient",
            )
            records.append(
                {
                    "relation_type": "produces",
                    "source_id": source_id,
                    "target_id": value["output_id"],
                }
            )
            if value["mode"] == "shapeless":
                for target_id in input_ids:
                    records.append(
                        {
                            "relation_type": "consumes",
                            "source_id": source_id,
                            "target_id": target_id,
                        }
                    )
            else:
                for index, target_id in enumerate(input_ids):
                    records.append(
                        {
                            "relation_type": f"key_{chr(ord('A') + index)}",
                            "source_id": source_id,
                            "target_id": target_id,
                        }
                    )

        elif source_kind == "smelting_recipe":
            if not item_ids:
                raise TemplateBlocked(
                    f"TEMPLATE_RESOURCE_RELATION_TARGET_REQUIRED: {source_id}: item"
                )
            schema = {
                "type": "object",
                "properties": {
                    "output_id": {
                        "type": "string",
                        "enum": list(item_ids),
                    },
                    "ingredient_id": {
                        "type": "string",
                        "enum": list(item_ids),
                    },
                },
                "required": ["output_id", "ingredient_id"],
                "additionalProperties": False,
            }
            value = _relation_selector(
                router,
                template,
                normalized,
                selector_id=f"smelting:{source_id}",
                selector_context={
                    **selector_base,
                    "candidate_item_ids": list(item_ids),
                },
                response_schema=schema,
                progress=progress,
                checkpoint=checkpoint,
                instruction=(
                    "Resolve this cooking recipe with exactly one input item and "
                    "exactly one output item."
                ),
            )
            records.extend(
                (
                    {
                        "relation_type": "consumes",
                        "source_id": source_id,
                        "target_id": value["ingredient_id"],
                    },
                    {
                        "relation_type": "produces",
                        "source_id": source_id,
                        "target_id": value["output_id"],
                    },
                )
            )

        else:
            candidates_by_kind = {
                kind: [
                    entity_id
                    for entity_id, candidate_kind in entity_kind_by_id.items()
                    if candidate_kind == kind
                ]
                for kind in ("item", "block", "entity")
            }
            candidates_by_kind = {
                kind: ids for kind, ids in candidates_by_kind.items() if ids
            }
            if not candidates_by_kind:
                raise TemplateBlocked(
                    f"TEMPLATE_RESOURCE_RELATION_TARGET_REQUIRED: {source_id}: tag member"
                )
            kind_schema = {
                "type": "object",
                "properties": {
                    "member_kind": {
                        "type": "string",
                        "enum": list(candidates_by_kind),
                    },
                },
                "required": ["member_kind"],
                "additionalProperties": False,
            }
            kind_value = _relation_selector(
                router,
                template,
                normalized,
                selector_id=f"tag-kind:{source_id}",
                selector_context={
                    **selector_base,
                    "candidate_member_kinds": list(candidates_by_kind),
                },
                response_schema=kind_schema,
                progress=progress,
                checkpoint=checkpoint,
                instruction=(
                    "Choose the single Minecraft registry member kind grouped by "
                    "this tag."
                ),
            )
            member_kind = kind_value["member_kind"]
            candidate_ids = candidates_by_kind[member_kind]
            member_ids = _select_distinct_relation_ids(
                router,
                template,
                normalized,
                selector_id=f"tag-members:{source_id}:{member_kind}",
                selector_context={
                    **selector_base,
                    "member_kind": member_kind,
                },
                candidate_ids=list(candidate_ids),
                max_count=len(candidate_ids),
                progress=progress,
                checkpoint=checkpoint,
                noun="registry tag member",
            )
            for target_id in member_ids:
                records.append(
                    {
                        "relation_type": "contains",
                        "source_id": source_id,
                        "target_id": target_id,
                    }
                )

    return records, resource_sources


def _pair_relation_prompt_context(
    normalized: dict[str, Any],
    source_entity: dict[str, Any],
    target_entity: dict[str, Any],
    entity_by_id: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Scope relation evidence to its endpoints without dropping global clauses.

    Older record callers without provenance retain the full context.  Authored
    requirements that have no entity owner also remain visible to every pair.
    Every relation decision therefore sees both endpoint clauses and all global
    relation constraints, rather than repeatedly pre-filling the entire graph.
    """

    full = {
        "requirements": normalized.get("requirements", []),
        "design_contexts": normalized.get("design_contexts", []),
    }
    requirements = full["requirements"]
    if not isinstance(requirements, list) or any(
        not isinstance(row, dict) or not isinstance(row.get("requirement_id"), str)
        for row in requirements
    ):
        return full
    if any(
        not isinstance(entity.get("requirement_refs"), list)
        or any(not isinstance(ref, str) for ref in entity["requirement_refs"])
        for entity in entity_by_id.values()
    ):
        return full

    known_ids = {row["requirement_id"] for row in requirements}
    owned_ids = {
        ref
        for entity in entity_by_id.values()
        for ref in entity["requirement_refs"]
    }
    if not owned_ids.issubset(known_ids):
        raise TemplateBlocked("TEMPLATE_RELATION_REQUIREMENT_REF_UNKNOWN")

    # A clause without any entity owner can describe global world/progression
    # rules and must remain visible even for a pair with no shared owner.
    visible_ids = (
        (known_ids - owned_ids)
        | set(source_entity["requirement_refs"])
        | set(target_entity["requirement_refs"])
    )
    selected = [
        row for row in requirements if row["requirement_id"] in visible_ids
    ]
    links = normalized.get("requirement_design_contexts")
    if not isinstance(links, list) or any(
        not isinstance(link, dict)
        or not isinstance(link.get("requirement_id"), str)
        or "design_context" not in link
        for link in links
    ):
        return {**full, "requirements": selected}

    relevant_contexts: list[Any] = []
    for link in links:
        if link["requirement_id"] in visible_ids:
            ctx = link["design_context"]
            if ctx not in relevant_contexts:
                relevant_contexts.append(ctx)
    return {"requirements": selected, "design_contexts": relevant_contexts}


def _item_transfer_evidence(normalized, pair_context):
    """Retain immutable source text and its requirement identity, not a model paraphrase."""
    evidence = []

    def add(requirement_id, value):
        if isinstance(value, str):
            if value.strip() and not any(
                row["requirement_id"] == requirement_id and row["text"] == value
                for row in evidence
            ):
                evidence.append({"id": f"e{len(evidence)}",
                                 "requirement_id": requirement_id, "text": value})
        elif isinstance(value, dict):
            for child in value.values():
                add(requirement_id, child)
        elif isinstance(value, (list, tuple)):
            for child in value:
                add(requirement_id, child)

    add("", normalized.get("requirement"))
    for row in pair_context.get("requirements", ()):
        if isinstance(row, dict):
            requirement_id = row.get("requirement_id", "")
            add(requirement_id, row.get("requirement"))
            add(requirement_id, row.get("source_records"))
    return evidence


def _classify_selected_drop(router, template, normalized, *, edge,
                            source_entity, target_entity, pair_context,
                            progress, checkpoint):
    """Select a cause and its existing witness together; never regenerate evidence.

    A single choice binds the event to a host-owned record. It cannot express
    an inconsistent positive event with absent evidence, nor corrupt a quote
    while copying serialized worksheet text. The host retains the original
    record verbatim and maps only destructive causes to native loot tables.
    """
    evidence = _item_transfer_evidence(normalized, pair_context)
    source_kind = source_entity["kind"]
    native_event = {"block": "block_break", "entity": "entity_death"}.get(source_kind)
    if native_event is None:
        raise TemplateBlocked("TEMPLATE_LOOT_OWNER_KIND_INVALID")
    selections = {
        f"{event}:{row['id']}": (event, row)
        for row in evidence
        for event in (native_event, "runtime_item_output")
    }
    schema = {
        "type": "object", "additionalProperties": False,
        "properties": {
            "selection": {"type": "string",
                          "enum": ["not_required", *selections]},
        },
        "required": ["selection"],
    }
    decision = _relation_selector(
        router, template, normalized,
        selector_id=f"item-transfer-cause-v2:{edge['source_id']}:{edge['target_id']}",
        selector_context={
            "source_entity": source_entity, "target_entity": target_entity,
            "proposed_edge": edge, "evidence": evidence,
        },
        response_schema=schema, progress=progress, checkpoint=checkpoint,
        instruction=(
            "Classify the actual event that causes this specific item transfer. "
            "block_break means the source block itself is broken and its loot "
            "table awards the item; entity_death means the source entity dies "
            "and its loot table awards the item. An interaction, recipe result, "
            "inventory transfer, overflow drop, reward, or item spawn during a "
            "live action is runtime_item_output, never destructive-event loot. "
            "If no supplied evidence establishes this transfer between these "
            "endpoints choose not_required. Otherwise choose event:evidence_id "
            "from the supplied choices using the record that establishes the "
            "transfer. Do not reproduce or paraphrase the evidence text. "
            "The host retrieves the selected original record."
        ),
    )
    # The enum is enforced by the existing selector, including checkpoint reads.
    selected = decision["selection"]
    if selected == "not_required":
        return None
    event, witness = selections[selected]
    return {
        **edge,
        "relation_type": "drops" if event == native_event else "runtime_item_output",
        "transfer_evidence": {"event": event,
                              "requirement_id": witness["requirement_id"],
                              "source_clause": witness["text"]},
    }


def _propose_endpoint_relations(router, template, normalized, *, entities,
                                source_ids, relation_types, progress, checkpoint):
    """Discover sparse typed edges without enumerating each entity pair in prompts.

    A page contains several sources of the same type and all compatible targets.
    The finite output schema is derived from type compatibility, not an LLM's
    prediction of which endpoint pairs might be relevant. Cross-feature and
    global evidence remain available, and independent pair adjudication still
    owns acceptance. Only actual proposed edges are expanded into pair records.
    """
    from .token_budgeted_text import token_budgeted_array
    from .llama_finish_reason_contract import (
        CONTEXT_PRESSURE, OUTPUT_EXHAUSTED, completion_boundary_error,
    )

    by_kind = {}
    for source in source_ids:
        by_kind.setdefault(entities[source]["kind"], []).append(source)

    def ids_schema(ids):
        return {"type": "string", "enum": list(ids)}

    def resolve_page(sources, targets):
        source_kind = entities[sources[0]]["kind"]
        native_event = {"block": "block_break", "entity": "entity_death"}.get(source_kind)
        # Group target endpoints by identical allowed ordinary relation sets.
        # This is linear in catalogue size, independent of the number of sources.
        groups, transfers = {}, []
        for target in targets:
            if len(sources) == 1 and target == sources[0]:
                continue
            kinds = tuple(kind for kind in relation_types
                          if relation_type_supported_for_content_pair(
                              kind, source_kind, entities[target]["kind"]))
            ordinary = tuple(kind for kind in kinds if kind != "drops")
            if ordinary:
                groups.setdefault(ordinary, []).append(target)
            if native_event and "drops" in kinds:
                transfers.append(target)
        eligible = set(transfers)
        for group in groups.values():
            eligible.update(group)
        if not eligible:
            return []
        targets = [target for target in targets if target in eligible]

        def union_refs(ids):
            return {"requirement_refs": list(dict.fromkeys(
                ref for entity_id in ids
                for ref in entities[entity_id].get("requirement_refs", ())))}

        combined = _pair_relation_prompt_context(
            normalized, union_refs(sources), union_refs(targets), entities)
        evidence = _item_transfer_evidence(normalized, combined)
        witnesses = {row["id"]: row for row in evidence}
        branches = []

        def add_branch(properties):
            branches.append({"type": "object", "properties": properties,
                             "required": list(properties), "additionalProperties": False})

        for kinds, group in groups.items():
            add_branch({"source_id": ids_schema(sources), "target_id": ids_schema(group),
                        "relation_type": ids_schema(kinds)})
        if transfers and witnesses:
            add_branch({"source_id": ids_schema(sources), "target_id": ids_schema(transfers),
                        "relation_type": ids_schema(["drops"]),
                        "event": ids_schema([native_event, "runtime_item_output"]),
                        "evidence_id": ids_schema(witnesses)})
        if not branches:
            return []
        schema = {"type": "object", "properties": {"relations": token_budgeted_array(
            branches[0] if len(branches) == 1 else {"anyOf": branches})},
            "required": ["relations"], "additionalProperties": False}
        try:
            value = _relation_selector(
                router, template, normalized,
                selector_id="relation-endpoint-v2:" + _record_key([sources, targets]),
                selector_context={
                    **combined,
                    "original_requirement": normalized.get("requirement"),
                    "source_entities": [entities[x] for x in sources],
                    "target_entities": [entities[x] for x in targets],
                    "ordinary_relation_groups": [
                        {"relation_types": list(kinds), "target_ids": group}
                        for kinds, group in groups.items()],
                    "transfer_target_ids": transfers if witnesses else [],
                    "transfer_evidence": evidence if transfers else [],
                },
                response_schema=schema, progress=progress, checkpoint=checkpoint,
                instruction=(
                    "Propose only actual directed relations supported by the supplied "
                    "requirements and entity roles. Return source_id, target_id and "
                    "relation_type for each necessary edge. Do not include self edges, "
                    "duplicates, or speculative dependencies from shared feature membership. "
                    "Consider every source; an empty list is valid. For drops include the "
                    "actual event and evidence_id: destruction or death versus a live "
                    "runtime item output. Do not copy evidence text. "
                    "Do not confuse an implementation detail with a relation between objects."
                ),
            )
        except Exception as exc:
            boundary = completion_boundary_error(exc)
            if boundary is None or boundary.kind not in {CONTEXT_PRESSURE, OUTPUT_EXHAUSTED}:
                raise
            # Preserve the entire candidate domain on retry: split only one
            # dimension at a time. No heuristic pruning or fixed edge limit.
            if len(sources) > 1 and len(sources) >= len(targets):
                mid = len(sources) // 2
                return [*resolve_page(sources[:mid], targets),
                        *resolve_page(sources[mid:], targets)]
            if len(targets) > 1:
                mid = len(targets) // 2
                return [*resolve_page(sources, targets[:mid]),
                        *resolve_page(sources, targets[mid:])]
            if len(sources) > 1:
                mid = len(sources) // 2
                return [*resolve_page(sources[:mid], targets),
                        *resolve_page(sources[mid:], targets)]
            raise
        selected = {}
        for item in value["relations"]:
            source, target = item["source_id"], item["target_id"]
            if source == target:
                continue
            kind = item["relation_type"]
            edge = {"source_id": source, "target_id": target, "relation_type": kind}
            if kind == "drops":
                event = item["event"]
                witness = witnesses[item["evidence_id"]]
                edge["relation_type"] = "drops" if event == native_event else "runtime_item_output"
                edge["transfer_evidence"] = {"event": event,
                    "requirement_id": witness["requirement_id"], "source_clause": witness["text"]}
            selected.setdefault((edge["relation_type"], source, target), edge)
        return list(selected.values())

    # Group up to eight sources into one page; pressure-driven subdivision
    # retains full coverage. Different source kinds never share a type schema.
    jobs = tuple(tuple(ids[start:start + 8])
                 for ids in by_kind.values() for start in range(0, len(ids), 8))
    return deterministic_model_map(
        router, jobs, lambda sources: resolve_page(list(sources), list(entities)),
        role="planner", thread_name_prefix="design-relation-endpoint",
    )


def _run_relations(router, identifier, context, progress, checkpoint):
    template = load_record_template(identifier)
    normalized = task_context(template, context)
    entity_ids = normalized.get("entity_ids")
    if not isinstance(entity_ids, list):
        raise TemplateBlocked("TEMPLATE_RELATION_ENTITY_IDS_REQUIRED")
    if len(entity_ids) != len(set(entity_ids)):
        raise TemplateBlocked("TEMPLATE_RELATION_ENTITY_IDS_DUPLICATE")

    relation_types = _relation_vocabulary()
    raw_entities = normalized.get("entities")
    if not isinstance(raw_entities, list):
        raise TemplateBlocked("TEMPLATE_RELATION_ENTITIES_REQUIRED")
    entity_kind_by_id: dict[str, str] = {}
    entity_by_id: dict[str, dict[str, Any]] = {}
    for entity in raw_entities:
        if not isinstance(entity, dict):
            raise TemplateBlocked("TEMPLATE_RELATION_ENTITY_INVALID")
        entity_id = entity.get("entity_id")
        kind = entity.get("kind")
        if not isinstance(entity_id, str) or not isinstance(kind, str):
            raise TemplateBlocked("TEMPLATE_RELATION_ENTITY_INVALID")
        if entity_id in entity_kind_by_id and entity_kind_by_id[entity_id] != kind:
            raise TemplateBlocked(f"TEMPLATE_RELATION_ENTITY_KIND_CONFLICT: {entity_id}")
        entity_kind_by_id[entity_id] = kind
        entity_by_id[entity_id] = dict(entity)
    if set(entity_ids) != set(entity_kind_by_id):
        raise TemplateBlocked("TEMPLATE_RELATION_ENTITY_CONTEXT_MISMATCH")

    safe_checkpoint = serialized_callback(checkpoint)
    from .content_relation_adjudication import (
        add_block_entity_host_candidates, adjudicate_relation_graph, recover_missing_physical_hosts,
    )
    physical_candidates = add_block_entity_host_candidates([], entity_by_id)
    physical_pairs = {
        (row["source_id"], row["target_id"]): _pair_relation_prompt_context(
            normalized, entity_by_id[row["source_id"]], entity_by_id[row["target_id"]], entity_by_id)
        for row in physical_candidates
    }
    physical_resolution = recover_missing_physical_hosts(
        router, template, normalized, [], physical_candidates, entities=entity_by_id,
        pair_contexts=physical_pairs, progress=progress, checkpoint=safe_checkpoint)
    if context.get("require_explicit_physical_hosts"):
        from .physical_owner_recovery import PhysicalHostSetUnresolved
        for source, contract in physical_resolution[1].items():
            if contract["mode"] != "existing_blocks":
                raise PhysicalHostSetUnresolved(source, mode=contract["mode"])
    resource_records, resource_sources = _resource_source_relations(
        router,
        template,
        normalized,
        entity_kind_by_id=entity_kind_by_id,
        entity_by_id=entity_by_id,
        progress=progress,
        checkpoint=safe_checkpoint,
    )
    def run_source(source_id):
        from .token_budgeted_text import token_budgeted_array
        from .llama_finish_reason_contract import (
            CONTEXT_PRESSURE, OUTPUT_EXHAUSTED, completion_boundary_error,
        )
        source_entity = entity_by_id[source_id]
        native_event = {"block": "block_break", "entity": "entity_death"}.get(
            source_entity["kind"])
        targets = []
        pair_contexts = {}
        for target_id in entity_ids:
            if target_id == source_id:
                continue
            kinds = [
                kind for kind in relation_types
                if relation_type_supported_for_content_pair(
                    kind, entity_kind_by_id[source_id], entity_kind_by_id[target_id])
            ]
            if not kinds:
                continue
            targets.append({"id": target_id, "allowed_relations": kinds,
                            "entity": entity_by_id[target_id]})
            pair_contexts[target_id] = _pair_relation_prompt_context(
                normalized, source_entity, entity_by_id[target_id], entity_by_id)
        if not targets:
            return []

        def resolve_page(rows):
            combined = {"requirements": [], "design_contexts": []}
            for key in combined:
                seen = set()
                for target in rows:
                    for value in pair_contexts[target["id"]].get(key, ()):
                        identity = _record_key(value)
                        if identity not in seen:
                            seen.add(identity)
                            combined[key].append(value)
            evidence = _item_transfer_evidence(normalized, combined)
            witnesses = {row["id"]: row for row in evidence}
            # The first pass proposes edges. A separate pair-local adjudication
            # below owns acceptance, including destructive event classification.
            ordinary, transfers = {}, {}
            for target in rows:
                for kind in target["allowed_relations"]:
                    if kind == "drops":
                        if native_event and witnesses:
                            transfers["t" + str(len(transfers))] = target["id"]
                    else:
                        ordinary["r" + str(len(ordinary))] = (kind, target["id"])
            branches = []
            if ordinary:
                branches.append({"type": "object", "properties": {
                    "edge": {"type": "string", "enum": list(ordinary)},
                }, "required": ["edge"], "additionalProperties": False})
            if transfers:
                branches.append({"type": "object", "properties": {
                    "edge": {"type": "string", "enum": list(transfers)},
                    "event": {"type": "string", "enum": [native_event, "runtime_item_output"]},
                    "evidence_id": {"type": "string", "enum": list(witnesses)},
                }, "required": ["edge", "event", "evidence_id"], "additionalProperties": False})
            if not branches:
                return []
            schema = {"type": "object", "properties": {
                "relations": token_budgeted_array(
                    branches[0] if len(branches) == 1 else {"anyOf": branches}),
            }, "required": ["relations"], "additionalProperties": False}
            try:
                value = _relation_selector(
                    router, template, normalized,
                    selector_id=f"relation-sparse-v1:{source_id}:{rows[0]['id']}:{rows[-1]['id']}",
                    selector_context={
                        **combined, "source_entity": source_entity,
                        "target_entities": [row["entity"] for row in rows],
                        "ordinary_edges": {key: {"relation_type": kind, "target_id": target}
                                           for key, (kind, target) in ordinary.items()},
                        "item_transfer_edges": transfers,
                        "transfer_evidence": evidence,
                    },
                    response_schema=schema, progress=progress, checkpoint=safe_checkpoint,
                    instruction=(
                        "Return only actual directed relationships established by the "
                        "source requirements and the content roles. An empty list is valid. "
                        "Do not infer dependencies, upgrades, unlocks or UI relations just "
                        "because two objects participate in the same feature. For an item "
                        "transfer, select its edge, its actual event and the source evidence ID "
                        "together. Block destruction or entity death is loot; crafting, "
                        "interaction, rewards, and inventory overflow are runtime outputs. "
                        "If both events are genuinely required, return both. Do not copy "
                        "the evidence text. Do not add a speculative relationship to fill "
                        "the list. The requested count is determined by actual relationships."
                    ),
                )
            except Exception as exc:
                boundary = completion_boundary_error(exc)
                if (boundary is None or boundary.kind not in {CONTEXT_PRESSURE, OUTPUT_EXHAUSTED}
                        or len(rows) <= 1):
                    raise
                midpoint = len(rows) // 2
                return [*resolve_page(rows[:midpoint]), *resolve_page(rows[midpoint:])]
            selected = {}
            for item in value["relations"]:
                key = item["edge"]
                if key in ordinary:
                    kind, target = ordinary[key]
                    edge = {"relation_type": kind, "source_id": source_id, "target_id": target}
                else:
                    target = transfers[key]
                    event = item["event"]
                    witness = witnesses[item["evidence_id"]]
                    edge = {
                        "relation_type": "drops" if event == native_event else "runtime_item_output",
                        "source_id": source_id, "target_id": target,
                        "transfer_evidence": {"event": event,
                                              "requirement_id": witness["requirement_id"],
                                              "source_clause": witness["text"]},
                    }
                identity = (edge["relation_type"], source_id, target)
                selected.setdefault(identity, edge)
            # Collect proposals before independent adjudication. The audit
            # can share its evidence catalogue across multiple sources while
            # still binding each decision to its own pair-local witnesses.
            return list(selected.values())

        return resolve_page(targets)

    source_ids = tuple(source_id for source_id in entity_ids if source_id not in resource_sources)
    if normalized.get("relation_discovery_contract") == "typed_endpoint_batch_v2":
        pair_results = _propose_endpoint_relations(
            router, template, normalized, entities=entity_by_id,
            source_ids=source_ids, relation_types=relation_types,
            progress=progress, checkpoint=safe_checkpoint,
        )
    else:
        # Legacy callers/checkpoints retain their exact selector contract.
        pair_results = deterministic_model_map(
            router, source_ids, run_source, role="planner",
            thread_name_prefix="design-relation-source",
        )
    records: list[dict[str, Any]] = []
    seen: set[str] = set()
    for record in resource_records:
        key = _record_key(record)
        if key not in seen:
            seen.add(key)
            records.append(record)
    candidates = {}
    for pair_records in pair_results:
        for record in pair_records:
            key = (record["relation_type"], record["source_id"], record["target_id"])
            candidates.setdefault(key, record)
    proposals = add_block_entity_host_candidates(candidates.values(), entity_by_id)
    pairs = {(row["source_id"], row["target_id"]) for row in proposals}
    selected_contexts = {
        (source, target): _pair_relation_prompt_context(
            normalized, entity_by_id[source], entity_by_id[target], entity_by_id)
        for source, target in sorted(pairs)
    }
    audited, metadata = adjudicate_relation_graph(router, template, normalized, proposals,
        entities=entity_by_id, pair_contexts=selected_contexts, progress=progress, checkpoint=safe_checkpoint,
        physical_resolution=physical_resolution)
    normalized.update(metadata)
    for record in audited:
        key = _record_key(record)
        if key not in seen:
            seen.add(key)
            records.append(record)
    return records, normalized


def run_record_template(
    router,
    identifier: str,
    *,
    context: dict[str, Any],
    allowed_refs=(),
    progress=None,
    checkpoint=None,
):
    """Resolve one declared concern without model-owned continuation or termination."""
    template = load_record_template(identifier)
    normalized = task_context(template, context)

    if identifier in _EXACT_SINGLE:
        record = run_single_record_template(
            router,
            identifier,
            context=normalized,
            progress=progress,
            checkpoint=checkpoint,
        )
        return {
            "records": [record],
            "reason": "",
            "evidence_refs": _evidence_refs(normalized, allowed_refs),
        }

    if identifier == "design/decision":
        records, normalized = _run_decisions(
            router, identifier, normalized, progress, checkpoint
        )
    elif identifier == "design/content_property":
        records, normalized = _run_properties(
            router, identifier, normalized, progress, checkpoint
        )
    elif identifier == "design/content_entity":
        records, normalized = _run_entities(
            router, identifier, normalized, progress, checkpoint
        )
    elif identifier == "design/content_relation":
        records, normalized = _run_relations(
            router, identifier, normalized, progress, checkpoint
        )
    elif identifier == "design/content_domains":
        batch = run_bounded_record_template(
            router,
            identifier,
            context=normalized,
            allowed_refs=allowed_refs,
            progress=progress,
            checkpoint=checkpoint,
        )
        batch["records"] = _normalize_content_domain_records(batch["records"])
        return batch
    else:
        return run_bounded_record_template(
            router,
            identifier,
            context=normalized,
            allowed_refs=allowed_refs,
            progress=progress,
            checkpoint=checkpoint,
        )

    return {
        "records": records,
        "reason": "" if records else "No applicable records in the supplied context.",
        "evidence_refs": _evidence_refs(normalized, allowed_refs),
        **relation_result_metadata(identifier, normalized),
    }


__all__ = ["TemplateBlocked", "run_record_template"]
