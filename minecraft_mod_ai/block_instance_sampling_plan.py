"""Close sampled block ownership over approved content and canonical state.

A model selects a physical block from a closed catalogue; the host derives
its registry type, scheduling ABI and artifact dependency. Auxiliary block
entities are backend storage/lifecycle objects, never extra gameplay blocks.
"""
from __future__ import annotations

import hashlib
import json
import re
from copy import deepcopy
from dataclasses import replace

from jsonschema import Draft202012Validator

KEY = "block_instance_sampling"
BINDING = KEY + "_json"


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":")).encode()).hexdigest()


def _behavior_hash(row):
    return _digest({key: row.get(key, [] if key.endswith(("reads", "writes")) else "")
                    for key in ("behavior_id", "requirement_id", "intent", "source_quote", "trigger", "effects",
                                "state_reads", "state_writes", "runtime_state_reads", "runtime_state_writes",
                                "event_binding")})


def _canonical_block_names(plan):
    return {row["name"] for row in plan.structured_sections.get("state_model", {}).get("specification", {})
            .get("variables", ()) if row.get("owner") == "block"}


def _candidate_blocks(plan):
    design = plan.content_design
    blocks = {row["subject"] for row in design.get("_implementation_facts", ())
              if row.get("fact_type") == "BLOCK_EXISTS"}
    modules = {row["module_id"] for row in design.get("modules", ()) if row.get("kind") == "block"}
    return {row["entity_id"]: row for row in design.get("_content_entities", ())
            if row.get("kind") == "block" and row["entity_id"] in blocks & modules}


def _eligible_behaviors(plan):
    names = _canonical_block_names(plan)
    # The block-scoped data port, not a gameplay theme, requires an instance.
    # Preserve pinned and native occurrences. New unbound observations must
    # select a complete exact set using the closed semantic choice below.
    from .source_occurrence_integrity import occurrence_family
    from .source_behavior_presentation import presentation_behavior_ids
    from .host_action_occurrence import select_original_player_action
    receipts = {r.get("behavior_id"): r for r in
                plan.request_scope.get("source_ui_behavior_plan", {}).values()}
    client = presentation_behavior_ids(plan.request_scope)
    return {row["behavior_id"]: row for row in plan.request_scope.get("behavior_requirements", ())
            if row.get("source_status", "grounded") == "grounded"
            and row.get("trigger") and not row.get("event_binding") and not row.get("source_site_ref")
            and row["behavior_id"] not in client
            and names.intersection((*row.get("state_reads", ()), *row.get("state_writes", ())))
            and (receipts.get(row["behavior_id"], {}).get("occurrence", {}).get("family") == "sampled_world_clock"
                 or (row["behavior_id"] not in receipts and occurrence_family(row) is None
                     and select_original_player_action(row) is None))}

def _owned_blocks(row, catalogue):
    return {key: item for key, item in catalogue.items()
            if row["requirement_id"] in item.get("requirement_refs", ())}


def _choose(router, row, candidates):
    schema = {"type": "object", "properties": {"block": {"type": "string", "enum": ["SOURCE_REQUIRED", *sorted(candidates)]}},
              "required": ["block"], "additionalProperties": False}
    answer = router.generate_structured_data("planner", [
        {"role": "system", "content": "Choose a placed-block instance sampling backend ONLY for an original autonomous recurring condition on an actual approved block instance. Each server tick exposes this exact instance, its world and its coordinate; a separate predicate and activation contract implement the requested timing. Player actions, block placement, destruction, UI actions, unrelated native events and incomplete ownership must choose SOURCE_REQUIRED. Select the exact registered block type, never a name created by you. No Java."},
        {"role": "user", "content": json.dumps({"behavior": row, "approved_blocks": list(candidates.values())}, ensure_ascii=False)}],
        data_name="select_block_instance_sampling_owner_" + row["behavior_id"], parameters=schema)
    Draft202012Validator(schema).validate(answer)
    return answer["block"]


def _receipt(row, block):
    return {"behavior_sha256": _behavior_hash(row), "requirement_id": row["requirement_id"], "block": block}


def _group_receipt(row, blocks):
    return {"behavior_sha256": _behavior_hash(row), "requirement_id": row["requirement_id"],
            "blocks": sorted(blocks)}


def receipt_blocks(receipt):
    if not isinstance(receipt, dict):
        raise ValueError("BLOCK_INSTANCE_SAMPLING_RECEIPT_INVALID")
    if "blocks" in receipt:
        blocks = receipt["blocks"]
        if (not isinstance(blocks, list) or any(not isinstance(v, str) or not v for v in blocks)
                or blocks != sorted(set(blocks)) or "SOURCE_REQUIRED" in blocks or "block" in receipt):
            raise ValueError("BLOCK_INSTANCE_SAMPLING_RECEIPT_INVALID")
        return tuple(blocks)
    block = receipt.get("block")
    if not isinstance(block, str) or not block:
        raise ValueError("BLOCK_INSTANCE_SAMPLING_RECEIPT_INVALID")
    return () if block == "SOURCE_REQUIRED" else (block,)


def receipt_matches(row, receipt):
    blocks = receipt_blocks(receipt)
    return receipt == (_group_receipt(row, blocks) if "blocks" in receipt
                       else _receipt(row, receipt["block"]))


def extend_sampling_read_edges(original, updated, receipt):
    """Retain physical ownership when adding approved reads on that owner."""
    if not receipt_matches(original, receipt):
        raise ValueError("BLOCK_INSTANCE_SAMPLING_BEHAVIOR_DRIFT")
    if (any(original.get(k) != updated.get(k)
            for k in (set(original) | set(updated)) - {"state_reads"})
            or not set(original.get("state_reads", ())) <= set(updated.get("state_reads", ()))):
        raise ValueError("BLOCK_INSTANCE_SAMPLING_READ_EXTENSION_INVALID")
    return (_group_receipt(updated, receipt_blocks(receipt)) if "blocks" in receipt
            else _receipt(updated, receipt["block"]))


def _choose_group(router, row, candidates, *, delegated=None):
    from .model_finite_selection import membership_schema, selected_members
    ids = sorted(candidates)
    schema = {"type": "object", "properties": {"blocks": membership_schema(ids)},
              "required": ["blocks"], "additionalProperties": False}
    answer = router.generate_structured_data("planner", [
        {"role": "system", "content": (
            "Select the COMPLETE set of existing registered block types whose individual placed "
            "instances must be evaluated by the original recurring state observation. A separate "
            "activation/condition contract will implement its timing. Each approved candidate "
            "has one boolean selection port: true includes that type and false excludes it. "
            "Set all ports false if this is an exact random/scheduled tick, interaction, "
            "placement, destruction, UI, lifecycle event, world-wide aggregate, or cannot "
            "independently be evaluated on each instance. A host clock delegation already "
            "performs the global phase assignment; select actual placed receivers for the "
            "remaining per-instance effects, not a second global clock owner. "
            "Include every eligible type, not an illustrative example. Do not invent Java or block IDs.")},
        {"role": "user", "content": json.dumps({"behavior": row, "approved_blocks": list(candidates.values()),
                                               "host_clock_delegations": delegated or {}},
                                              ensure_ascii=False)}],
        data_name="select_block_instance_sampling_group_" + row["behavior_id"], parameters=schema)
    Draft202012Validator(schema).validate(answer)
    return selected_members(ids, answer["blocks"])


def bind_sampling_plan(router, plan, version):
    if not re.fullmatch(r"26\.(?:1|2)(?:\.[0-9]+)?", version):
        return plan
    catalogue = _candidate_blocks(plan)
    behaviors = _eligible_behaviors(plan)
    prior = plan.request_scope.get(KEY, {})
    result = {}
    for identity, row in behaviors.items():
        candidates = _owned_blocks(row, catalogue)
        if not candidates:
            continue
        old = prior.get(identity)
        if old and receipt_matches(row, old) and set(receipt_blocks(old)) <= candidates.keys():
            result[identity] = old
            continue
        legacy = any(r.get("behavior_id") == identity for r in
                     plan.request_scope.get("source_ui_behavior_plan", {}).values())
        delegated = plan.request_scope.get("clock_behavior_delegations", {}).get(identity)
        result[identity] = (_receipt(row, _choose(router, row, candidates))
                            if legacy and len(candidates) == 1 and not delegated
                            else _group_receipt(row, _choose_group(router, row, candidates, delegated=delegated)))
    if result == prior:
        return plan
    return replace(plan, request_scope={**plan.request_scope, KEY: result})


def checked_sampling_plan(plan):
    catalogue = _candidate_blocks(plan)
    rows = _eligible_behaviors(plan)
    result = {}
    for identity, receipt in plan.request_scope.get(KEY, {}).items():
        row = rows.get(identity)
        if row is None or not receipt_matches(row, receipt):
            raise ValueError("BLOCK_INSTANCE_SAMPLING_BEHAVIOR_DRIFT: " + identity)
        blocks = receipt_blocks(receipt)
        if not blocks:
            continue
        if not set(blocks) <= _owned_blocks(row, catalogue).keys():
            raise ValueError("BLOCK_INSTANCE_SAMPLING_CONTENT_OWNER_DRIFT: " + identity)
        result[identity] = deepcopy(receipt)
    return result


def sampling_entity_id(block):
    return "mmm_instance_" + hashlib.sha256(block.encode()).hexdigest()[:20]


def extend_sampling_artifacts(plan, modules, facts, *, host_sets, make_module, make_fact, fact_type):
    selected = checked_sampling_plan(plan)
    reverse = {block: owner for owner, blocks in host_sets.items() for block in blocks}
    existing = {module.module_id for module in modules}
    new_modules, new_facts = [], []
    groups = {receipt_blocks(row) for row in selected.values()}
    # Allocate complete multi-host sets first. Singleton listeners can reuse
    # their own field on a shared registry; nonidentical overlapping groups
    # may not borrow an ALL event that would fire for unintended hosts.
    for blocks in sorted(groups, key=lambda group: (-len(group), group)):
        known = {reverse[b] for b in blocks if b in reverse}
        if known:
            if (len(known) != 1 or any(b not in reverse for b in blocks)
                    or (len(blocks) > 1 and {b for b, owner in reverse.items()
                                              if owner in known} != set(blocks))):
                raise ValueError("BLOCK_INSTANCE_SAMPLING_GROUP_CONFLICT: " + ",".join(blocks))
            continue
        owner = sampling_entity_id(blocks[0]) if len(blocks) == 1 else "mmm_instance_" + _digest(blocks)[:20]
        if owner in existing:
            raise ValueError("BLOCK_INSTANCE_SAMPLING_AUXILIARY_ID_COLLISION: " + owner)
        existing.add(owner)
        reqs = sorted({row["requirement_id"] for row in selected.values()
                       if set(receipt_blocks(row)) & set(blocks)})
        new_modules.append(make_module(owner, "block_entity", {"requirement_refs": reqs,
            "implementation_obligations": ["Materialize the exact registered blocks' instance lifecycle."]}))
        new_facts.append(make_fact(owner + ".exists", fact_type.BLOCK_ENTITY_EXISTS, owner,
                                    parent_requirement=reqs[0], source_clause="Host-owned instance sampling lifecycle"))
        for i, block in enumerate(blocks):
            reverse[block] = owner
            value = {"relation": "requires"}
            if len(blocks) > 1:
                value["relation_evidence"] = {"contract": "mmm/block-instance-sampling-host-v1",
                    "attachment": "physical_block_entity_host", "host_entity": owner,
                    "host_block": block, "host_blocks": list(blocks),
                    "source_clause": "Host-owned instance sampling lifecycle"}
            new_facts.append(make_fact(owner + (".host" if len(blocks) == 1 else ".host." + str(i)),
                                       fact_type.CONTENT_RELATION, owner, block, value,
                                       parent_requirement=reqs[0]))
    return (*modules, *new_modules), (*facts, *new_facts)

def bind_feature_sampling_contracts(plan, bindings, requirement_ids):
    receipts = {key: row for key, row in checked_sampling_plan(plan).items()
                if row["requirement_id"] in requirement_ids}
    if receipts:
        bindings[BINDING] = json.dumps(receipts, sort_keys=True, separators=(",", ":"))


def validate_sampling_state_owners(plan):
    """Check receiver identity before generating instance Java.

    The concrete sampling event supplies a block and world, not a player
    or team. The final inspected callback contract remains mandatory.
    """
    owners = {v["name"]: v.get("owner") for v in plan.structured_sections.get(
        "state_model", {}).get("specification", {}).get("variables", ())}
    behaviors = {row["behavior_id"]: row for row in plan.request_scope.get("behavior_requirements", ())}
    from .placed_instance_plan import sampled_actor_reads
    linked = sampled_actor_reads(plan)
    available = {"server", "global", "system", "world", "dimension", "block"}
    for identity, receipt in plan.request_scope.get(KEY, {}).items():
        if not receipt_blocks(receipt):
            continue
        row = behaviors.get(identity)
        if row is None or not receipt_matches(row, receipt):
            raise ValueError("BLOCK_INSTANCE_SAMPLING_BEHAVIOR_DRIFT: " + identity)
        accesses = (set(row.get("state_reads", ())) - set(linked.get(identity, ())))
        accesses.update(row.get("state_writes", ()))
        missing = sorted({(name, owners[name]) for name in accesses
                          if name in owners and owners[name] not in available})
        if missing:
            raise ValueError("BLOCK_INSTANCE_SAMPLING_STATE_OWNER_UNSATISFIED: "
                             + identity + ": " + json.dumps(missing, ensure_ascii=False))
