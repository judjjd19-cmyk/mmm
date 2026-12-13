"""Lower typed source-operation graphs before callback/state ownership freezes."""
from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace

from .source_operation_graph import (
    SCHEMA, AFTER, RETAIN, GRANT, RESTORE, digest, detached_event, tokens,
    source_catalogue, project, assemble_decision, slice_tokens,
)

KEY = "autonomous_native_partitions"
DECISIONS = "source_operation_graph_decisions"


def _rows(scope):
    return {row["behavior_id"]: row for row in scope.get("behavior_requirements", ())}


def _retire(scope, ids, requirements):
    for key in ("native_inventory_transaction_contracts", "behavior_execution_owners",
                "clock_behavior_delegations", "cross_scope_dataflow_decisions",
                "cross_scope_dataflow_owners", "callback_state_owner_rebindings"):
        table = scope.get(key, {})
        if isinstance(table, dict):
            for identity in ids:
                table.pop(identity, None)
    for rid in requirements:
        scope.get("placed_instance_state_contracts", {}).pop(rid, None)


def _rebind_sampling(scope, previous, current):
    from .block_instance_sampling_plan import receipt_matches, receipt_blocks, _group_receipt, _receipt
    table = scope.get("block_instance_sampling", {})
    bid = previous["behavior_id"]
    prior = table.get(bid)
    if prior is not None:
        if receipt_matches(previous, prior):
            table[bid] = (_group_receipt(current, receipt_blocks(prior)) if "blocks" in prior
                          else _receipt(current, prior["block"]))
        else:
            table.pop(bid, None)


def restore_legacy_partitions(plan):
    """Reopen pre-graph decisions from their original source, not regex replay."""
    scope = deepcopy(plan.request_scope)
    receipts = scope.get(KEY, {})
    legacy = {bid: r for bid, r in receipts.items() if r.get("schema") != SCHEMA}
    if not legacy:
        return plan
    rows = _rows(scope)
    branches = plan.structured_sections.get("algorithm", {}).get("specification", {}).get("branches", ())
    retired, affected = set(), set()
    for bid, receipt in legacy.items():
        original = deepcopy(receipt["original_behavior"])
        native_id, index = receipt["break_behavior_id"], receipt["source_branch_index"]
        previous, native = rows[bid], rows[native_id]
        if (original["behavior_id"] != bid or digest(original) != receipt["original_sha256"]
                or not 0 <= index < len(branches) or digest(branches[index]) != receipt["source_branch_sha256"]
                or any(r.get("requirement_id") != original["requirement_id"]
                       or r.get("source_quote") != original["source_quote"] for r in (previous, native))):
            raise ValueError("SOURCE_OPERATION_LEGACY_PROVENANCE_DRIFT")
        # Preserve later approved access extensions, not the obsolete effect split.
        original["state_reads"] = list(dict.fromkeys([*original.get("state_reads", ()),
                                                       *previous.get("state_reads", ())]))
        _rebind_sampling(scope, previous, original)
        rows[bid] = original
        del rows[native_id]
        retired.update((bid, native_id))
        affected.add(original["requirement_id"])
        del receipts[bid]
    scope["behavior_requirements"] = list(rows.values())
    _retire(scope, retired, affected)
    return replace(plan, request_scope=scope)


def validate_partitions(plan):
    scope = plan.request_scope
    rows = _rows(scope)
    for bid, receipt in scope.get(KEY, {}).items():
        original = receipt["original_behavior"]
        catalogue = source_catalogue(plan.structured_sections, original["requirement_id"])
        if (receipt.get("schema") != SCHEMA or original["behavior_id"] != bid
                or digest(original) != receipt["original_sha256"]
                or digest(catalogue) != receipt["source_sha256"]):
            raise ValueError("SOURCE_OPERATION_PROVENANCE_DRIFT: " + bid)
        retained, native, identity, restore = project(original, catalogue, receipt["decision"])
        current, action = rows.get(bid, {}), rows.get(identity, {})
        if (identity != receipt["break_behavior_id"] or restore != receipt["restore_substrate"]
                or current.get("intent") != retained or current.get("effects") != retained
                or action.get("intent") != native or action.get("effects") != native
                or action.get("trigger") != "Player breaks the placed block instance."
                or any(r.get("requirement_id") != original["requirement_id"]
                       or r.get("source_quote") != original["source_quote"] for r in (current, action))
                or action.get("state_writes")
                or not set(original.get("state_writes", ())) <= set(current.get("state_writes", ()))
                or not set(original.get("state_reads", ())) <= set(current.get("state_reads", ()))
                or not set(original.get("state_reads", ())).union(original.get("state_writes", ())) <= set(action.get("state_reads", ()))
                or set(action.get("runtime_state_writes", ())) !=
                    ({"player.inventory", "block.state"} if restore else {"player.inventory"})
                or (action.get("event_binding") and action["event_binding"] != AFTER)):
            raise ValueError("SOURCE_OPERATION_EXECUTION_DRIFT: " + bid)


def _author(router, original, catalogue, peers, declarations, event):
    from .fixed_template_generation import generate_fixed_planner_value

    # The model only selects compact ports. The host reconstructs actual
    # source intervals. No unbounded response containing copied prose.
    fields = {str(i): ref for i, ref in enumerate(catalogue)}
    choices = list(fields)
    witness_ports = {
        "backend": {"type": "string", "enum": [GRANT, RESTORE]},
        "activation": {"type": "string", "enum": choices},
        "effect": {"type": "string", "enum": choices},
        "condition": {"type": "string", "enum": ["none", *choices]},
    }
    route_schema = {"anyOf": [
        {"type": "object", "properties": {"backend": {"const": RETAIN}},
         "required": ["backend"], "additionalProperties": False},
        {"type": "object", "properties": witness_ports,
         "required": list(witness_ports), "additionalProperties": False}]}
    used = {name for row in [original, *peers] for name in
            (*row.get("state_reads", ()), *row.get("state_writes", ()))}
    context = {"operation": original,
               "source_fields": {key: catalogue[ref] for key, ref in fields.items()},
               "same_requirement_operations": peers,
               "state_declarations": {name: value for name, value in declarations.items() if name in used},
               "available_native_event": event,
               "backends": {
                   RETAIN: "One existing occurrence suffices; no independent removed-instance output.",
                   GRANT: "Independent completed block removal, detached state read, player inventory output.",
                   RESTORE: "Same, plus restore the underlying substrate of an approved above-target placement."}}
    route = generate_fixed_planner_value(router, (
        {"role": "system", "content": (
            "Select an executable backend for the existing operation. Retain unless the approved "
            "source requires an independent removed-instance player output not already owned by "
            "a sibling. Select source field IDs for the independent activation, output and "
            "condition if any. Choose substrate restoration only if approved. No prose or code.")},
        {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
    ), response_schema=route_schema)
    if route["backend"] == RETAIN:
        return {"backend": RETAIN}

    # Resolve one bounded range of each chosen source field. References and
    # source bytes are immutable; the model never retypes a source quote.
    spans = []
    for role in ("activation", "effect", "condition"):
        key = route[role]
        if key == "none":
            continue
        ref = fields[key]
        value = catalogue[ref]
        words = tokens(value)
        shape = {"type": "object", "properties": {
            "start": {"type": "integer", "minimum": 0, "maximum": len(words) - 1},
            "end": {"type": "integer", "minimum": 1, "maximum": len(words)}},
            "required": ["start", "end"], "additionalProperties": False}
        selected = generate_fixed_planner_value(router, (
            {"role": "system", "content": (
                "Select the exact contiguous token interval establishing the assigned evidence role. "
                "start is inclusive and end exclusive. Do not add effects or new words.")},
            {"role": "user", "content": json.dumps({
                "role": role, "backend": route["backend"], "source_tokens": list(enumerate(words)),
                "operation": original["effects"]}, ensure_ascii=False)},
        ), response_schema=shape,
            validate_planner_value=lambda r: slice_tokens(value, r["start"], r["end"]))
        spans.append({"role": role, "ref": ref, **selected})

    # Fixed length vectors make coverage a property of the wire format,
    # rather than asking the model to remember a final interval boundary.
    words = tokens(original["effects"])
    owners = []
    evidence = [{"role": row["role"], "quote": slice_tokens(
                    catalogue[row["ref"]], row["start"], row["end"])} for row in spans]
    for start in range(0, len(words), 96):
        page = words[start:start + 96]
        schema = {"type": "object", "properties": {"owners": {
            "type": "array", "items": {"type": "string", "enum": ["O", "N", "B"]},
            "minItems": len(page), "maxItems": len(page)}},
            "required": ["owners"], "additionalProperties": False}
        answer = generate_fixed_planner_value(router, (
            {"role": "system", "content": (
                "Assign every numbered effect token one owner in order: O original occurrence, "
                "N independent native occurrence, B shared condition needed by both. "
                "Keep complete conditions, negations, quantities and effects with their owner. "
                "The native operation must not repeat the original state update. No new text.")},
            {"role": "user", "content": json.dumps({
                "backend": route["backend"], "original_trigger": original["trigger"],
                "all_effects": original["effects"], "evidence": evidence,
                "previous_page_tail": owners[-16:],
                "tokens": list(enumerate(page, start))}, ensure_ascii=False)},
        ), response_schema=schema)
        owners.extend(answer["owners"])
    decision = assemble_decision(route["backend"], owners, catalogue, spans)
    project(original, catalogue, decision)
    return decision


def partition_autonomous_breaks(plan, router=None, *, author=None):
    """Resolve every eligible stateful operation against actual native ports.

    A source with no independent removed-instance operation is retained.
    No text pattern, named gameplay subject or daily timing is a split gate.
    """
    validate_partitions(plan)
    preflight = getattr(router, "_mmm_callback_abi_preflight", None) or {}
    event = detached_event(preflight.get("events", ()))
    if event is None:
        return plan
    scope = deepcopy(plan.request_scope)
    rows = _rows(scope)
    receipts = scope.setdefault(KEY, {})
    decisions = scope.setdefault(DECISIONS, {})
    variables = {v["name"]: v for v in plan.structured_sections.get("state_model", {}).get(
        "specification", {}).get("variables", ())}
    attached = {r.get("behavior_id") for r in scope.get("source_ui_behavior_plan", {}).values()}
    synthetic = {r["break_behavior_id"] for r in receipts.values()}
    from .source_occurrence_integrity import occurrence_family
    affected, retired = set(), set()
    for bid, row in list(rows.items()):
        if (bid in attached or bid in receipts or bid in synthetic
                or row.get("source_status", "grounded") != "grounded"
                or row.get("event_binding") or row.get("source_site_ref")
                or row.get("runtime_state_writes") or occurrence_family(row) is not None
                or not any(variables.get(name, {}).get("owner") == "block"
                           for name in row.get("state_writes", ()))):
            continue
        rid = row["requirement_id"]
        catalogue = source_catalogue(plan.structured_sections, rid)
        if not catalogue or len(tokens(row["effects"])) < 2:
            continue
        peers = [r for other, r in rows.items() if other != bid and r["requirement_id"] == rid]
        original = deepcopy(row)
        key = digest([SCHEMA, original, catalogue, peers, variables, event])
        prior = decisions.get(bid)
        if prior and prior["input_sha256"] == key:
            decision = prior["decision"]
        else:
            decision = (author or _author)(router, original, catalogue, peers, variables, event)
        projected = project(original, catalogue, decision)
        decisions[bid] = {"input_sha256": key, "decision": decision}
        if projected is None:
            continue
        retained, native, identity, restore = projected
        if identity in rows:
            raise ValueError("SOURCE_OPERATION_ID_COLLISION")
        row["intent"] = row["effects"] = retained
        _rebind_sampling(scope, original, row)
        reads = list(dict.fromkeys([*original.get("state_reads", ()), *original.get("state_writes", ())]))
        rows[identity] = {"behavior_id": identity, "requirement_id": rid,
            "source_quote": original["source_quote"], "intent": native, "effects": native,
            "trigger": "Player breaks the placed block instance.", "source_status": "grounded",
            "state_reads": reads, "state_writes": [],
            "runtime_state_writes": ["player.inventory"] + (["block.state"] if restore else [])}
        receipts[bid] = {"schema": SCHEMA, "original_behavior": original,
                         "original_sha256": digest(original), "source_sha256": digest(catalogue),
                         "decision": decision, "break_behavior_id": identity,
                         "restore_substrate": restore}
        retired.add(bid)
        affected.add(rid)
    scope["behavior_requirements"] = list(rows.values())
    _retire(scope, retired, affected)
    if scope == plan.request_scope:
        return plan
    result = replace(plan, request_scope=scope)
    validate_partitions(result)
    return result


def break_owner(scope, behavior_id):
    return next((r for r in scope.get(KEY, {}).values() if r["break_behavior_id"] == behavior_id), None)
