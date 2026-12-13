"""Bound native item transfer obligations, independent of content names."""
from __future__ import annotations

import json
from copy import deepcopy
from dataclasses import replace
from jsonschema import Draft202012Validator

from .placed_instance_plan import _digest, _source
from .host_action_occurrence import select_original_player_action
from .source_occurrence_integrity import occurrence_family
from .source_behavior_presentation import presentation_behavior_ids

KEY = "native_inventory_transaction_contracts"
BINDING = KEY + "_json"
OPERATIONS = ("consume_held", "consume_inventory", "grant_inventory")


def _candidates(plan):
    scope = plan.request_scope
    if not plan.structured_sections.get("state_model"):
        return {}
    ui = {r.get("behavior_id") for r in scope.get("source_ui_behavior_plan", {}).values()}
    client = presentation_behavior_ids(scope)
    return {r["behavior_id"]: r for r in scope.get("behavior_requirements", ())
            if r.get("source_status", "grounded") == "grounded"
            and r["behavior_id"] not in client
            and (r["behavior_id"] in ui or select_original_player_action(r) is not None
                 or occurrence_family(r) in {"block_use", "item_use", "block_break"})}


def _receipt(row, operations):
    return {"source_sha256": _digest(_source(row)), "requirement_id": row["requirement_id"],
            "operations": operations}


def _validate_ops(ops):
    if (not isinstance(ops, list) or len(ops) != len(set(ops))
            or not set(ops) <= set(OPERATIONS)
            or ops != [op for op in OPERATIONS if op in ops]):
        raise ValueError("NATIVE_INVENTORY_OPERATION_CONTRACT_INVALID")


def checked_inventory_plan(plan):
    saved = plan.request_scope.get(KEY, {})
    if not isinstance(saved, dict):
        raise ValueError("NATIVE_INVENTORY_PLAN_INVALID")
    candidates = _candidates(plan)
    if set(saved) - candidates.keys():
        raise ValueError("NATIVE_INVENTORY_BEHAVIOR_DRIFT")
    for bid, entry in saved.items():
        _validate_ops(entry["operations"])
        if entry != _receipt(candidates[bid], entry["operations"]):
            raise ValueError("NATIVE_INVENTORY_SOURCE_DRIFT")
    return saved


def bind_inventory_plan(router, plan, version):
    if router is None or not version.startswith("26."):
        return plan
    old = checked_inventory_plan(plan)
    candidates = _candidates(plan)
    if not candidates:
        return plan
    result = {}
    for bid, row in candidates.items():
        if bid in old:
            result[bid] = old[bid]
            continue
        schema = {"type": "object", "properties": {"operations": {"type": "array",
                   "items": {"type": "string", "enum": list(OPERATIONS)},
                   "uniqueItems": True, "maxItems": len(OPERATIONS)}},
                  "required": ["operations"], "additionalProperties": False}
        response = router.generate_structured_data("planner", [
            {"role": "system", "content": (
                "Classify the ORIGINAL server effect's mandatory player inventory transfers. "
                "Choose consume_held only when the original action consumes the actual held stack "
                "(not another matching item elsewhere), consume_inventory for requested ingredient "
                "stacks in main inventory, grant_inventory for item outputs delivered to inventory. "
                "Each selected operation may transfer a typed list of stacks. All selected inputs "
                "and outputs form one atomic transaction; insufficient input or capacity rejects "
                "without consumption, output or canonical state change. Do not select a mutation "
                "for a read-only display, inventory check, passive observation, equipment change, "
                "world-only drop or unrelated action. Do not invent item IDs, Java or counts.")},
            {"role": "user", "content": json.dumps({"behavior": row}, ensure_ascii=False)}],
            data_name="select_native_inventory_transaction_" + bid, parameters=schema)
        Draft202012Validator(schema).validate(response)
        ops = [op for op in OPERATIONS if op in response["operations"]]
        result[bid] = _receipt(row, ops)
    if result == old:
        return plan
    return replace(plan, request_scope={**deepcopy(plan.request_scope), KEY: result})


def inventory_required(plan):
    return any(r["operations"] for r in checked_inventory_plan(plan).values())


def feature_inventory_bindings(plan, requirements):
    return {bid: r for bid, r in checked_inventory_plan(plan).items()
            if r["operations"] and r["requirement_id"] in requirements}


def resolve_inventory_bindings(bindings, behaviors, state_contracts):
    data = json.loads(bindings.get(BINDING) or "{}")
    if not data:
        return {}
    from .placed_instance_dispatch import OWNER
    model = bindings.get(OWNER)
    if not model or not any(c.get("owner") == model and c.get("inventory_transaction")
                            for c in state_contracts):
        raise ValueError("NATIVE_INVENTORY_TRANSACTION_NOT_MATERIALIZED")
    rows = {r["behavior_id"]: r for r in behaviors}
    result = {}
    for bid, receipt in data.items():
        _validate_ops(receipt["operations"])
        row = rows.get(bid)
        if row is None or receipt != _receipt(row, receipt["operations"]) or not receipt["operations"]:
            raise ValueError("NATIVE_INVENTORY_SOURCE_DRIFT")
        # No arbitrary native effect may share the reversible inventory
        # backend. Dedicated reversible participants are required first.
        if set(row.get("runtime_state_writes") or ()) - {"block.state", "player.inventory"}:
            raise ValueError("NATIVE_INVENTORY_UNSUPPORTED_SIDE_EFFECT: " + bid)
        result[bid] = {**receipt, "state_owner": model}
    return result


def actor_expression(api, inputs):
    from .host_callback_state_context import _receivers, _PLAYERS
    players = _receivers(api, inputs, _PLAYERS[:1])
    if len(players) != 1:
        raise ValueError("NATIVE_INVENTORY_ACTOR_ABI_REQUIRED")
    return players[0][1]


def render_inventory_stages(router, scoped, *, frame, backend, data_name):
    if backend is None:
        raise ValueError("NATIVE_INVENTORY_TYPED_VALUES_REQUIRED")
    plan = frame["host_inventory_transaction"]
    owner = plan["state_owner"]
    from .host_verified_callback_ops import _callback_parameters
    parameters = _callback_parameters(frame)
    result = []
    for op in plan["operations"]:
        if op == "consume_held":
            hand = [name for kind, name in parameters if kind == "net.minecraft.world.InteractionHand"]
            if len(hand) != 1:
                raise ValueError("NATIVE_INVENTORY_HELD_HAND_ABI_REQUIRED")
            value = backend.value(router, scoped, data_name=data_name + "_consume_held",
                frame=frame, java_type="int", purpose="Compute the exact positive quantity consumed from the original held item.")
            expression = owner + ".stageHeldConsume(" + hand[0] + ", " + value + ")"
        else:
            value = backend.value(router, scoped, data_name=data_name + "_" + op,
                frame=frame, java_type="java.util.List<net.minecraft.world.item.ItemStack>",
                purpose=("Compute the exact original required input item stacks, with positive counts."
                         if op == "consume_inventory" else
                         "Compute the exact original output item stacks, with positive counts."))
            method = "stageInventoryConsume" if op == "consume_inventory" else "stageInventoryGrant"
            expression = owner + "." + method + "(" + value + ")"
        result.append("if (!(" + expression + ")) return false;")
    return result


def wrap_inventory_dispatch(plan, event, api, names, body, results, *, after_success=""):
    actor = actor_expression(api, list(zip(event["parameters"], names, strict=True)))
    applied = "__mmmInventoryApplied"
    code = [f"final boolean {applied} = {plan['state_owner']}.runInventoryCallback({actor}, () -> {{",
            body, "});"]
    if after_success:
        code.append("if (" + applied + ") {\n" + after_success + "\n}")
    if results:
        code.append(f"return {applied} ? {results['handled']} : {results['unhandled']};")
    return "\n".join(code)
