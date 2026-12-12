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
    # Only an existing independent sampled occurrence contract may enter this
    # backend. Neither content names nor new trigger vocabulary select it.
    sampled = {receipt.get("behavior_id") for receipt in
               plan.request_scope.get("source_ui_behavior_plan", {}).values()
               if receipt.get("occurrence", {}).get("family") == "sampled_world_clock"}
    return {row["behavior_id"]: row for row in plan.request_scope.get("behavior_requirements", ())
            if row.get("source_status", "grounded") == "grounded"
            and row.get("trigger") and not row.get("event_binding")
            and row["behavior_id"] in sampled
            and names.intersection((*row.get("state_reads", ()), *row.get("state_writes", ())))}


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
        if old and old.get("block") in {"SOURCE_REQUIRED", *candidates} and old == _receipt(row, old["block"]):
            result[identity] = old
            continue
        result[identity] = _receipt(row, _choose(router, row, candidates))
    if result == prior:
        return plan
    return replace(plan, request_scope={**plan.request_scope, KEY: result})


def checked_sampling_plan(plan):
    catalogue = _candidate_blocks(plan)
    rows = _eligible_behaviors(plan)
    result = {}
    for identity, receipt in plan.request_scope.get(KEY, {}).items():
        row = rows.get(identity)
        if row is None or not isinstance(receipt, dict) or receipt != _receipt(row, receipt.get("block")):
            raise ValueError("BLOCK_INSTANCE_SAMPLING_BEHAVIOR_DRIFT: " + identity)
        if receipt["block"] == "SOURCE_REQUIRED":
            continue
        if receipt["block"] not in _owned_blocks(row, catalogue):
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
    for block in sorted({row["block"] for row in selected.values()} - set(reverse)):
        owner = sampling_entity_id(block)
        if owner in existing:
            raise ValueError("BLOCK_INSTANCE_SAMPLING_AUXILIARY_ID_COLLISION: " + owner)
        reqs = sorted({row["requirement_id"] for row in selected.values() if row["block"] == block})
        new_modules.append(make_module(owner, "block_entity", {"requirement_refs": reqs,
            "implementation_obligations": ["Materialize the exact registered block's instance lifecycle."]}))
        new_facts.extend((make_fact(owner + ".exists", fact_type.BLOCK_ENTITY_EXISTS, owner,
                                    parent_requirement=reqs[0], source_clause="Host-owned instance sampling lifecycle"),
                          make_fact(owner + ".host", fact_type.CONTENT_RELATION, owner, block,
                                    {"relation": "requires"}, parent_requirement=reqs[0])))
    return (*modules, *new_modules), (*facts, *new_facts)


def bind_feature_sampling_contracts(plan, bindings, requirement_ids):
    receipts = {key: row for key, row in checked_sampling_plan(plan).items()
                if row["requirement_id"] in requirement_ids}
    if receipts:
        bindings[BINDING] = json.dumps(receipts, sort_keys=True, separators=(",", ":"))
