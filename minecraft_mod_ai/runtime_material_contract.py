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
_SCHEMA = "mmm/runtime-material-admission-v2"
RESOURCE_ROLES = "_material_resource_roles"
_OWNERS = ("conversion_material_admission.py", "source_recipe_collection.py",
           "recipe_item_identity.py", "conversion_dependencies.py",
           "content_design_graph.py", "runtime_data_record_views.py",
           "runtime_material_contract.py", "material_source_ports.py")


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
    from .material_source_ports import checked_material_source_ports
    source_ports = checked_material_source_ports(design)
    roles = design.get(RESOURCE_ROLES, {})
    if not isinstance(roles, Mapping):
        raise ValueError("RUNTIME_MATERIAL_RESOURCE_ROLES_INVALID")
    if not tables and not native and not roles:
        return None
    for index, entry in roles.items():
        if (not isinstance(index, str) or not index.isdecimal()
                or str(int(index)) != index or not isinstance(entry, Mapping)
                or set(entry) != {"source_record_sha256", "resource_role"}
                or entry["resource_role"] not in {"read_only_data", "material_transfer"}):
            raise ValueError("RUNTIME_MATERIAL_RESOURCE_ROLE_INVALID")
        owned = [row for row in tables.get(index, ())]
        owned.extend(node for node in native if node.get("source_resource_record_index") == int(index))
        if bool(owned) != (entry["resource_role"] == "material_transfer"):
            raise ValueError("RUNTIME_MATERIAL_RESOURCE_ROLE_PROJECTION_MISSING_OR_EXTRA: " + index)
        for row in owned:
            if row.get("source_record_sha256", row.get("source_resource_record_sha256")) != entry["source_record_sha256"]:
                raise ValueError("RUNTIME_MATERIAL_RESOURCE_SOURCE_DRIFT: " + index)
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
            "graph_sha256": _digest([tables, native, referenced, roles, source_ports])}


def stamp_authored_material_graph(design):
    # Only call after the graph compiler has successfully finished all
    # admission, material registration, property and relation lowering.
    receipt = material_receipt(design)
    if receipt is not None:
        design[KEY] = receipt
    else:
        design.pop(KEY, None)


def needs_material_reauthoring(design, source_rows=None):
    if not isinstance(design, Mapping):
        return False
    if source_rows is not None and design.get("_request_requirements"):
        from .content_design_contract import resource_definition_kind_for_data_resource
        from .authored_content_contract import data_resource_source_json
        expected = {str(i): hashlib.sha256(data_resource_source_json(row).encode("utf-8")).hexdigest()
                    for i, row in enumerate(source_rows)
                    if isinstance(row, Mapping) and row.get("source_requirement_id")
                    and resource_definition_kind_for_data_resource(str(row.get("kind") or "")) is None}
        roles = design.get(RESOURCE_ROLES, {})
        if (not isinstance(roles, Mapping) or set(roles) != set(expected)
                or any(not isinstance(roles[i], Mapping)
                       or roles[i].get("source_record_sha256") != digest
                       for i, digest in expected.items())):
            return True
    if (not design.get("_runtime_item_conversions") and not _native_recipe_nodes(design)
            and not design.get(RESOURCE_ROLES) and KEY not in design):
        return False
    try:
        receipt = material_receipt(design)
    except (TypeError, ValueError, KeyError):
        return True
    return receipt != design.get(KEY)


def invalidate_stale_material_projection(plan):
    rows = plan.structured_sections.get("resources_and_ui", {}).get("specification", {}).get("data_resources", ())
    if not needs_material_reauthoring(plan.content_design, rows):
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


def assert_material_graph_current(design, source_rows=None):
    if needs_material_reauthoring(design, source_rows):
        raise ValueError("RUNTIME_MATERIAL_REAUTHOR_REQUIRED: compile the preserved authored worksheet")
