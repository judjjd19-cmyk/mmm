"""Host-owned material graph identity across prepared and compiled snapshots.

A prepared Typed IR is a projection of content. A source worksheet survives a
change to material ownership; its old item modules, facts, relations and
compiled consumers do not. Never bless a legacy graph by adding a new stamp.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

KEY = "_runtime_material_admission"
_SCHEMA = "mmm/runtime-material-admission-v1"
_OWNERS = ("conversion_material_admission.py", "source_recipe_collection.py",
           "recipe_item_identity.py", "conversion_dependencies.py", "recipe_source_contract.py",
           "host_port_schema.py",
           "content_design_graph.py", "runtime_data_record_views.py",
           "runtime_material_contract.py", "physical_owner_recovery.py")


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _policy_identity():
    root = Path(__file__).resolve().parent
    return _digest([_SCHEMA, [(name, hashlib.sha256((root / name).read_bytes()).hexdigest())
                             for name in _OWNERS]])


def _native_recipe_nodes(design):
    return [node for node in design.get("_content_entities", ())
            if isinstance(node, Mapping)
            and node.get("host_derived_resource_definition")
            and node.get("kind") in {"crafting_recipe", "smelting_recipe"}]


def material_receipt(design):
    tables = design.get("_runtime_item_conversions", {})
    if not isinstance(tables, Mapping):
        raise ValueError("RUNTIME_MATERIAL_TABLE_INVALID")
    native = _native_recipe_nodes(design)
    if not tables and not native:
        return None
    entities = {}
    for node in design.get("_content_entities", ()):
        if not isinstance(node, Mapping) or not isinstance(node.get("entity_id"), str):
            raise ValueError("RUNTIME_MATERIAL_ENTITY_INVALID")
        if node["entity_id"] in entities:
            raise ValueError("RUNTIME_MATERIAL_ENTITY_DUPLICATE")
        entities[node["entity_id"]] = node
    referenced = {}
    for rows in tables.values():
        if not isinstance(rows, list) or not rows:
            raise ValueError("RUNTIME_MATERIAL_ROWS_INVALID")
        for row in rows:
            if not isinstance(row, Mapping) or not isinstance(row.get("ingredients"), list):
                raise ValueError("RUNTIME_MATERIAL_ROW_INVALID")
            for port in [*row["ingredients"], row.get("result")]:
                if not isinstance(port, str) or not port:
                    raise ValueError("RUNTIME_MATERIAL_PORT_INVALID")
                if port in entities:
                    node = entities[port]
                    if node.get("kind") not in {"item", "block"}:
                        raise ValueError("RUNTIME_MATERIAL_PORT_NOT_ITEM")
                    referenced[port] = {name: node.get(name) for name in
                                        ("kind", "role", "requirement_refs")}
                elif not port.startswith("minecraft:"):
                    raise ValueError("RUNTIME_MATERIAL_PORT_NOT_REGISTERED")
    # Native projections from ambiguous resources must not bypass the same
    # deployment identity merely because no runtime conversion table exists.
    for node in native:
        ports = node.get("recipe_collection_ingredients")
        result = node.get("recipe_collection_result")
        if not isinstance(ports, list) or not ports or not isinstance(result, str):
            raise ValueError("RUNTIME_MATERIAL_NATIVE_RECIPE_INVALID")
        for port in [*ports, result]:
            if port in entities:
                item = entities[port]
                if item.get("kind") not in {"item", "block"}:
                    raise ValueError("RUNTIME_MATERIAL_PORT_NOT_ITEM")
                referenced[port] = {name: item.get(name) for name in
                                    ("kind", "role", "requirement_refs")}
            elif not isinstance(port, str) or not port.startswith("minecraft:"):
                raise ValueError("RUNTIME_MATERIAL_PORT_NOT_REGISTERED")
    return {"schema": _SCHEMA, "policy_sha256": _policy_identity(),
            "graph_sha256": _digest([tables, native, referenced])}


def stamp_authored_material_graph(design):
    # Only call after the graph compiler has successfully finished all
    # admission, material registration, property and relation lowering.
    receipt = material_receipt(design)
    if receipt is not None:
        design[KEY] = receipt
    else:
        design.pop(KEY, None)


def _conversion_projection_stale(design):
    if not isinstance(design, Mapping):
        return False
    if (not design.get("_runtime_item_conversions") and not _native_recipe_nodes(design)
            and KEY not in design):
        return False
    try:
        receipt = material_receipt(design)
    except (TypeError, ValueError, KeyError):
        return True
    return receipt != design.get(KEY)


def needs_material_reauthoring(design):
    from .physical_owner_recovery import needs_physical_reauthoring
    return needs_physical_reauthoring(design) or _conversion_projection_stale(design)


def invalidate_stale_material_projection(plan):
    from .content_state_access import needs_lookup_recompile
    if (not needs_material_reauthoring(plan.content_design)
            and not needs_lookup_recompile(plan.structured_sections, plan.request_scope,
                                           plan.requested_prompt, plan.content_design)):
        return plan
    # All dependent content modules/facts and Typed IR must be reconstructed
    # together. The exact original source worksheet, request and preserved
    # recovery audit fields are retained. Do not surgically rename entities
    # after Java producers or resource files were frozen.
    preserved = {key: plan.content_design[key] for key in (
        "_planning_state", "_rejected_authored_transfer_rows",
        "_rejected_unrequested_asset_bundles") if key in plan.content_design}
    # Material identities are consumed by behavior bindings, native ports
    # and callbacks. Retire the whole dependent projection transactionally,
    # not just the UI receipt; otherwise old IDs survive re-authoring.
    from .source_phase_authority import invalidate_behavior_projection
    plan = invalidate_behavior_projection(plan)
    return replace(plan, content_design=preserved)


def assert_material_graph_current(design):
    if needs_material_reauthoring(design):
        raise ValueError("RUNTIME_MATERIAL_REAUTHOR_REQUIRED: compile the preserved authored worksheet")
