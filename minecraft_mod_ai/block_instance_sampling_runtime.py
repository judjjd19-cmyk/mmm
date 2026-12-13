"""Materialize the approved placed-instance event from actual prerequisite source."""
from __future__ import annotations

import json

from .block_instance_sampling_plan import BINDING, receipt_blocks, receipt_matches
from .block_instance_tick_abi import PARAMETERS, PROVENANCE, event_field


def requires_runtime_graph(bindings):
    from .native_inventory_plan import BINDING as INVENTORY_BINDING
    return any(bindings.get(key) for key in (BINDING, INVENTORY_BINDING, "source_behavior_completion_exports_json",
                                             "source_completion_bridge_exports_json"))


def _owner_blocks(owner):
    return owner.get("block_ids") or [owner.get("block_id")]


def _event(owner, behavior_id, selected):
    blocks = _owner_blocks(owner)
    field = (event_field(blocks.index(selected[0]), len(blocks)) if len(selected) == 1
             else "INSTANCE_TICK_ALL")
    name = owner["owner"]
    return {"event_id": name + "#" + field, "event_owner": name, "event_field": field,
            "event_interface": name + ".InstanceTickListener", "method": "tick",
            "parameters": list(PARAMETERS), "return_type": "void", "throws": [], "type_parameters": [],
            "behavior_id": behavior_id, "provenance": PROVENANCE,
            "producer_source_paths": [owner["path"]], "producer_source_sha256": owner["sha256"],
            **({"block_id": selected[0]} if len(selected) == 1
               else {"block_ids": list(selected)})}


def materialized_sampling_events(bindings, behaviors, owners):
    selected = json.loads(bindings.get(BINDING) or "{}")
    if not selected:
        return {}
    owners = tuple(owners.values())
    rows = {row["behavior_id"]: row for row in behaviors}
    result = {}
    for identity, receipt in selected.items():
        row = rows.get(identity)
        if row is None or not receipt_matches(row, receipt):
            raise ValueError("BLOCK_INSTANCE_SAMPLING_BEHAVIOR_DRIFT: " + identity)
        blocks = tuple(bindings["mod_id"] + ":" + block for block in receipt_blocks(receipt))
        if not blocks:
            raise ValueError("BLOCK_INSTANCE_SAMPLING_EMPTY_MATERIALIZED_OWNER: " + identity)
        matches = [owner for owner in owners
                   if (blocks[0] in _owner_blocks(owner) if len(blocks) == 1
                       else set(blocks) == set(_owner_blocks(owner)))]
        if len(matches) != 1:
            raise ValueError("BLOCK_INSTANCE_SAMPLING_MATERIALIZED_OWNER_REQUIRED: " + identity)
        result[identity] = _event(matches[0], identity, blocks)
    return result
