"""Separate physical item transfers from data-only registries before freezing IDs.

The model classifies only closed, host-addressed roles. The host removes
nonconsumed context, repairs only invalid ports, and rechecks the repaired
material graph before any Item registration or runtime row is published.
"""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json

from jsonschema import Draft202012Validator

from .token_budgeted_text import token_budgeted_array, token_budgeted_text


def _digest(value):
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                             separators=(",", ":")).encode()).hexdigest()


def generate_fixed_template_value(*args, **kwargs):
    from .fixed_template_generation import generate_fixed_template_value as generate
    return generate(*args, **kwargs)


def _infer(router, source, rows, schema, instruction, purpose):
    result = generate_fixed_template_value(
        router, "planner", (
            {"role": "system", "content": instruction},
            {"role": "user", "content": json.dumps({
                "source": source, "candidate_rows": rows,
            }, ensure_ascii=False, sort_keys=True)},
        ), response_schema=schema, enable_tools=False, description=purpose)
    Draft202012Validator(schema).validate(result)
    return result


def _object(fields):
    return {"type": "object", "properties": fields, "required": list(fields),
            "additionalProperties": False}


def _role_schema(rows):
    fields = {}
    for key, row in rows.items():
        count = len(row["ingredients"])
        fields[key] = _object({
            "inputs": {"type": "array", "minItems": count, "maxItems": count,
                       "items": {"type": "string", "enum": [
                           "consumed_item", "nonconsumed_context", "wrong_material"]}},
            "output": {"type": "string", "enum": ["produced_item", "wrong_material"]},
        })
    return _object(fields)


def _roles(router, source, rows):
    # Keep bounded structured responses for large tables; every host
    # address is still covered exactly once.
    from .execution_contract_policy import PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING
    from .model_output_atomicity_contract import effective_structured_output_token_ceiling
    schema = _role_schema(rows)
    if len(rows) > 1 and effective_structured_output_token_ceiling(
            schema, absolute_ceiling=None) > PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING:
        parts = list(rows.items())
        middle = len(parts) // 2
        return {**_roles(router, source, dict(parts[:middle])),
                **_roles(router, source, dict(parts[middle:]))}
    return _infer(router, source, rows, schema,
        "Classify the actual role of every existing candidate material port "
        "in this exact runtime transfer. consumed_item means the action takes "
        "that physical inventory item in the stated quantity. A placed host, "
        "station, tool retained after use, guard, registry entry, or read-only "
        "context is not a consumed item. wrong_material means a different "
        "physical item must occupy that port. produced_item means the action "
        "actually creates that physical inventory item; a record descriptor, "
        "logical recipe key, or data resource is not a produced item. Use the "
        "original source and execution behavior, not the proposed item kind "
        "alone. Classify every supplied position, including repetitions.",
        "Adjudicate physical material ports before registration")


def _item_ref(source):
    targets = [row["id"] for row in source["materialized_item_targets"]]
    identifier = {"type": "string", "pattern": r"^[a-z][a-z0-9_]{1,63}$", "maxLength": 64}
    new = _object({"new_item_id": identifier, "role": token_budgeted_text()})
    vanilla = token_budgeted_text(
        {"type": "string", "pattern": r"^minecraft:[a-z0-9_./-]+$"}, allow_pattern=True)
    return {"anyOf": [*([{"type": "string", "enum": targets}] if targets else []),
                      vanilla, new]}


def _repair(router, source, rows, decisions):
    fields = {}
    refs = _item_ref(source)
    for key, row in rows.items():
        decision = decisions[key]
        replacements = {
            "input_" + str(i): token_budgeted_array(refs, min_items=1)
            for i, role in enumerate(decision["inputs"]) if role == "wrong_material"
        }
        if decision["output"] == "wrong_material":
            replacements["result"] = refs
        if row.get("runtime_details") and (
                replacements or "nonconsumed_context" in decision["inputs"]):
            # Remove obsolete transfer references while retaining the actual
            # nonconsumed host as a guard/context in the source data.
            replacements["runtime_details"] = token_budgeted_text({"type": "string"})
        if replacements:
            fields[key] = _object(replacements)
    if not fields:
        return {}
    # Repair only the rejected positions. No other row, quantity, data
    # record, execution owner or approved port can be rewritten here.
    from .execution_contract_policy import PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING
    from .model_output_atomicity_contract import effective_structured_output_token_ceiling
    def page(keys):
        schema = _object({key: fields[key] for key in keys})
        if len(keys) > 1 and effective_structured_output_token_ceiling(
                schema, absolute_ceiling=None) > PLANNER_RECORD_PAGE_OUTPUT_TOKEN_CEILING:
            middle = len(keys) // 2
            return {**page(keys[:middle]), **page(keys[middle:])}
        return _infer(router, {**source, "rejected_port_roles": {
                key: decisions[key] for key in keys}},
            {key: rows[key] for key in keys}, schema,
            "Replace ONLY the rejected ports with actual consumed or produced "
            "physical inventory items. Use exact existing item IDs, or declare a "
            "new concrete item only if the source really requires it. A data "
            "record, placed machine, logical recipe identifier, state, or "
            "nonconsumed tool cannot be the replacement material. Do not "
            "replace a harvested item with a placed crop or resource block "
            "unless the original transfer actually consumes that block item. "
            "Preserve material quantities and the original distinct result. If "
            "runtime_details is requested, preserve the source-defined logical "
            "row identity, metadata, guards and contextual requirements while "
            "updating only the obsolete references to rejected material ports.",
            "Repair only rejected material ports")
    return page(list(fields))



def resolve_resource_role(router, source, *, progress=None, checkpoint=None):
    """Classify the exact source before any provisional recipe can bias it.

    This is an execution-owner decision, not an item registration decision.
    A data-only result preserves the original worksheet and its independent
    producer/consumer duties. It never discharges an actual gameplay action.
    """
    key = "material-resource-owner-v2:" + _digest(source)
    schema = _object({"resource_role": {"type": "string", "enum": [
        "read_only_data", "material_transfer"]}})
    saved = (progress or {}).get(key)
    if saved is None:
        answer = _infer(router, source, {}, schema,
            "Classify the execution ownership of the exact source record, "
            "independently of any proposed recipe rows. read_only_data is a "
            "configuration, definition, eligibility, lookup, or rule record "
            "that does not itself specify fixed consumed inventory-item to "
            "produced inventory-item mappings. The record may be consulted "
            "by a real action with its own placement, harvest, or inventory "
            "effects; that does not make this record a transfer. A world "
            "block/entity state is not an inventory debit or credit. A "
            "logical key, item tag, or record identifier is not an item. "
            "material_transfer means this exact record actually owns "
            "concrete consumed-material to produced-material mappings, "
            "including a collection that must be concretely authored from "
            "this source. An ingredient-category/tag-to-item-output recipe table "
            "owns a material mapping when its original action consumes the matched "
            "physical inputs and produces the declared item outputs. Material ports "
            "must be resolved to concrete identities later; a logical category itself "
            "is not an inventory item. A separate action merely using configuration "
            "is not enough. "
            "Preserve every independent source action and original data "
            "resource regardless of the chosen resource representation.",
            "Resolve exact source resource execution ownership")
        saved = {"decision": answer, "receipt_sha256": _digest([source, answer])}
        if checkpoint is not None:
            checkpoint(key, saved)
        elif isinstance(progress, dict):
            progress[key] = saved
    if (not isinstance(saved, dict) or set(saved) != {"decision", "receipt_sha256"}
            or saved["receipt_sha256"] != _digest([source, saved["decision"]])):
        raise ValueError("MATERIAL_RESOURCE_OWNER_CHECKPOINT_DRIFT")
    Draft202012Validator(schema).validate(saved["decision"])
    return saved["decision"]["resource_role"]


def admit_runtime_material_rows(router, source, rows, *, progress=None, checkpoint=None,
                                require_resource_authority=False, resource_role=None):
    """Return a validated, source-bound material collection without new side effects."""
    # Registration as an Item or BlockItem proves only its Java type.
    # Even an all-existing-item proposal needs the exact source resource to
    # own a physical transfer; data-only registries must not become recipes.
    candidates = {str(i): row for i, row in enumerate(rows)
                  if require_resource_authority
                  or (row.get("execution_owner") == "runtime_action"
                      and (source.get("source_execution_behaviors")
                           or source.get("source_registry_definitions")))}
    if not candidates:
        return rows
    identity = "material-role-admission-v5:" + _digest(
        [source, rows, require_resource_authority, resource_role])
    saved = (progress or {}).get(identity)
    if saved is not None:
        if not isinstance(saved, dict) or set(saved) != {"rows", "receipt_sha256"} or (
                saved["receipt_sha256"] != _digest(
                    [source, rows, require_resource_authority, resource_role, saved["rows"]])):
            raise ValueError("MATERIAL_ROLE_ADMISSION_CHECKPOINT_DRIFT")
        return deepcopy(saved["rows"])

    # Generic resources already have an exact, pre-inference owner decision.
    # Legacy direct recipe callers can still classify here, but the owner
    # decision is independent of provisional material rows in both cases.
    input_resource_role = resource_role
    if resource_role is None:
        resource_role = resolve_resource_role(router, source)
    if resource_role not in {"read_only_data", "material_transfer"}:
        raise ValueError("MATERIAL_RESOURCE_ROLE_INVALID")
    if resource_role == "read_only_data":
        # Apply the resource-level role to all its runtime rows, including
        # any rows that happened to use only pre-existing item IDs.
        # An ambiguous source adjudicated as data-only has NO authority
        # to create a vanilla recipe either. Legacy explicit recipe calls
        # retain their separately declared native artifacts.
        accepted = [] if require_resource_authority else [
            deepcopy(row) for row in rows if row.get("execution_owner") != "runtime_action"]
    else:
        # Once a resource admits transfers, classify every runtime row in
        # that same authority; context-only ports cannot survive as materials.
        candidates_all = {str(i): row for i, row in enumerate(rows)
                          if require_resource_authority
                          or row.get("execution_owner") == "runtime_action"}
        decisions = _roles(router, source, candidates_all)
        repairs = _repair(router, source, candidates_all, decisions)
        accepted = deepcopy(rows)
        changed = {}
        for key, row in candidates_all.items():
            decision = decisions[key]
            repair = repairs.get(key, {})
            inputs = []
            for i, (port, role) in enumerate(zip(row["ingredients"], decision["inputs"], strict=True)):
                if role == "consumed_item":
                    inputs.append(deepcopy(port))
                elif role == "wrong_material":
                    inputs.extend(deepcopy(repair["input_" + str(i)]))
                # Nonconsumed context remains part of the source execution
                # contract; it must never become an inventory debit.
            if not inputs:
                raise ValueError("MATERIAL_TRANSFER_HAS_NO_CONSUMED_ITEM")
            output = deepcopy(repair.get("result", row["result"]))
            new = {**row, "ingredients": inputs, "result": output,
                   "runtime_details": repair.get("runtime_details", row["runtime_details"])}
            accepted[int(key)] = new
            if new != row:
                changed[key] = new
        if changed:
            verified = _roles(router, source, changed)
            if any(row["output"] != "produced_item" or
                   any(role != "consumed_item" for role in row["inputs"])
                   for row in verified.values()):
                raise ValueError("MATERIAL_TRANSFER_PORT_REPAIR_UNRESOLVED")
    receipt = {"rows": accepted, "receipt_sha256": _digest(
        [source, rows, require_resource_authority, input_resource_role, accepted])}
    if checkpoint is not None:
        checkpoint(identity, receipt)
    elif isinstance(progress, dict):
        progress[identity] = receipt
    return accepted



def verify_changed_material_ports(router, source, before, after, *,
                                  progress=None, checkpoint=None):
    """Close identity/frontier repair's only remaining mutation boundary.

    A material graph can establish reachability, not whether an inventory
    debit implements the source. Verify only the rows that identity binding
    or frontier repair actually changed. No accepted row is sampled again.
    """
    if len(before) != len(after):
        raise ValueError("MATERIAL_TRANSFER_ROW_COUNT_DRIFT")
    rows = {}
    for i, (old, new) in enumerate(zip(before, after, strict=True)):
        if new[0] != old[0] or new[1] != old[1]:
            raise ValueError("MATERIAL_TRANSFER_OWNER_DRIFT")
        if new[0] == "runtime_action" and new != old:
            rows[str(i)] = {"execution_owner": new[0], "kind": new[1],
                            "ingredients": new[2], "result": new[3],
                            "runtime_details": new[4]}
    if not rows:
        return
    key = "material-final-port-admission-v1:" + _digest([source, rows])
    result = (progress or {}).get(key)
    if result is None:
        result = _roles(router, source, rows)
    Draft202012Validator(_role_schema(rows)).validate(result)
    if any(row["output"] != "produced_item" or
           any(role != "consumed_item" for role in row["inputs"])
           for row in result.values()):
        raise ValueError("MATERIAL_TRANSFER_FINAL_PORT_REPAIR_UNRESOLVED")
    if (progress or {}).get(key) is None:
        if checkpoint is not None:
            checkpoint(key, result)
        elif isinstance(progress, dict):
            progress[key] = result
