"""Complete metadata of an existing directed conversion table.

The immutable row IDs and ports are input addresses, not model output.
Only row-relative typed metadata is authored. The host assembles the full
map and its escaped paths before the ordinary data compiler sees it.
"""
from __future__ import annotations

import json


def author_conversion_metadata(delegate, *, table, record, source_quote,
                               identity, collect_pages, decode_nodes):
    from .runtime_data_record_views import extend_conversion_table

    nodes = []
    source = {key: value for key, value in record.items()
              if key not in {"runtime_conversion_table", "runtime_conversion_details",
                             "runtime_conversion_table_complete"}}
    details = record.get("runtime_conversion_details") or {}
    for ordinal, (key, fixed) in enumerate(table.items()):
        # IDs can contain arbitrary map-key characters. Do not let the
        # decoder invent an address, JSON Pointer or alternate row name.
        path = "/" + key.replace("~", "~0").replace("/", "~1")
        messages = [
            {"role": "system", "content": (
                "Complete only the additional typed properties of ONE existing "
                "conversion row. The host owns the row identifier, exact input "
                "ports including quantities, and output port. Do not author "
                "another row, a table wrapper, registry description, or another "
                "copy of those ports. Supply the additional concrete data fields "
                "needed for this row under the original record contract. Root "
                "children are property names of this row. No Java, no prose "
                "envelope, no JSON encoded as a string."
            )},
            {"role": "user", "content": json.dumps({
                "original_source_quote": source_quote,
                "original_data_contract": source,
                "current_fixed_row_id": key,
                "immutable_row": fixed,
                "row_details": details.get(key, ""),
                "task": "Author only this row's additional typed metadata fields.",
            }, ensure_ascii=False, sort_keys=True)},
        ]
        # Keep completed rows across an ordinary semantic repair of one row.
        # The model never sees the table's mutable addressing structure.
        for attempt in range(2):
            tree = collect_pages(delegate, messages,
                "design_data_row_" + identity + "_" + str(ordinal)
                + "_attempt_" + str(attempt), fixed_root_kind="map")
            value = decode_nodes(tree)
            # A repeated fixed field is not a new metadata property; its
            # authoritative value comes from the host. Omit its entire
            # subtree from the extension rather than rejecting the row.
            if not isinstance(value, dict):
                raise ValueError("DESIGN_CONVERSION_METADATA_MAP_REQUIRED")
            extension = {name: item for name, item in value.items() if name not in fixed}
            try:
                extend_conversion_table({key: fixed}, {key: extension}, record=record)
            except ValueError as exc:
                if attempt:
                    raise
                messages = [*messages, {"role": "user", "content": json.dumps({
                    "diagnostic": str(exc), "previous_metadata": extension,
                    "task": "Supply the missing additional concrete properties, "
                            "not any new or alternate identity fields.",
                }, ensure_ascii=False)}]
                continue
            # Paths are already validated by decode_nodes. Prefix only
            # the model's row-relative properties, omitting fixed ports.
            from .source_platform_data_compiler import _source_pointer
            nodes.append({"path": path, "kind": "map", "text": ""})
            for node in tree["nodes"]:
                if _source_pointer(node["path"])[0] not in fixed:
                    nodes.append({**node, "path": path + node["path"]})
            break
    return {"root_kind": "map", "root_text": "", "nodes": nodes}
