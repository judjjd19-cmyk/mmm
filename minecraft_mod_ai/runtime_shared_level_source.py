"""Transport an existing checked world read into another callback ABI.

The expression is not reauthored. Only the inspected level receiver changes;
all original operations, constants and result types remain the same.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping

_LEVEL = "net.minecraft.server.level.ServerLevel"
_BRIDGES = {
    "net.minecraft.commands.CommandSourceStack": {"getLevel"},
    "net.minecraft.server.level.ServerPlayer": {"level", "serverLevel", "getLevel"},
}


def is_shareable_level_source(plan):
    if (not isinstance(plan, Mapping)
            or plan.get("provenance") != "host_authored_checked_source_unverified"
            or plan.get("clock_registry_projection") is not None
            or plan.get("source_formula_receipt") is not None):
        return False
    receipt = plan.get("source_work_receipt") or {}
    graph = receipt.get("graph") or {}
    return (graph.get("inspected_receiver_types") == [_LEVEL]
            and (graph.get("binding") or {}).get("binding") == "world_state")


def rebind_level_source(plan, graph, callback_params, symbols):
    if not is_shareable_level_source(plan):
        return None
    from .java_region_parser import _parse, _text
    from .runtime_source_scheduler import verify_runtime_source_execution_receipt

    receipt = plan["source_work_receipt"]
    origin = receipt["graph"]
    if (origin.get("source_requirement_id") != graph.get("source_requirement_id")
            or origin.get("source_name") != graph.get("source_name")
            or origin.get("binding") != graph.get("binding")
            or graph.get("required_java_type") not in (None, plan["java_type"])):
        return None
    verify_runtime_source_execution_receipt(
        plan, behavior_id=origin["behavior_id"], source_name=origin["source_name"])
    hook = receipt["receipts"][origin["tasks"][0]["id"]]["result"]
    original = hook.get("callback_params") or []
    if len(original) != 1 or original[0].get("type") != _LEVEL:
        return None
    old_name = original[0]["name"]
    options = []
    for param in callback_params:
        kind, name = param.get("type"), param.get("name")
        if kind == _LEVEL:
            options.append((name, None))
        elif kind in _BRIDGES:
            for ref, row in symbols.items():
                if (isinstance(row, Mapping) and row.get("kind") == "METHOD"
                        and row.get("owner") == kind and row.get("name") in _BRIDGES[kind]
                        and row.get("return_type") == _LEVEL and not row.get("parameters")
                        and not row.get("throws") and int(row.get("access") or 0) & 9 == 1):
                    options.append((name + "." + row["name"] + "()", ref))
    if len(options) != 1:
        return None
    replacement, bridge = options[0]
    previous = receipt["last_result"]
    if any(ref not in symbols for ref in previous.get("source_symbol_refs", ())):
        return None
    expression = previous["expression"]
    prefix = "class Probe { Object read() { return "
    raw, tree = _parse(prefix + expression + "; } }")
    if tree.has_error:
        return None
    edits = []
    stack = [tree]
    while stack:
        node = stack.pop()
        if node.type in {"lambda_expression", "assignment_expression", "object_creation_expression",
                         "method_reference"}:
            return None
        if node.type == "identifier" and _text(raw, node) == old_name:
            parent = node.parent
            if (parent is None or parent.type not in {"method_invocation", "field_access"}
                    or parent.child_by_field_name("object") != node):
                return None
            edits.append((node.start_byte, node.end_byte))
        stack.extend(node.named_children)
    if not edits:
        return None
    for start, end in sorted(edits, reverse=True):
        raw = raw[:start] + replacement.encode("utf-8") + raw[end:]
    rebound = raw[len(prefix.encode("utf-8")):-5].decode("utf-8")
    # The suffix is the exact synthetic return-statement/class closure.
    if _parse(prefix + rebound + "; } }")[1].has_error:
        return None
    refs = sorted(set(previous["source_symbol_refs"]) | ({bridge} if bridge else set()))
    return {
        **previous, "expression": rebound, "source_symbol_refs": refs,
        "shared_level_origin": {
            "behavior_id": origin["behavior_id"],
            "result_sha256": hashlib.sha256(json.dumps(
                previous, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest(),
            "bridge_symbol": bridge,
        },
    }
