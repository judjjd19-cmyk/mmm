"""Fixed per-record source-platform support tasks for small Java models.

The content producer owns actual registered item/entity/data classes. A
source-platform worksheet record owns the separately implemented *connection*
to that content. Do not let a behavior registrar silently cover these records.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping


def source_platform_units(encoded, *, side):
    if not encoded:
        return []
    records = json.loads(encoded) if isinstance(encoded, str) else encoded
    if not isinstance(records, list):
        raise ValueError("SOURCE_PLATFORM_UNIT_LIST_INVALID")
    observed = set()
    units = []
    for row in records:
        if not isinstance(row, Mapping) or set(row) != {"record", "record_ref"}:
            raise ValueError("SOURCE_PLATFORM_UNIT_RECORD_INVALID")
        name = row["record_ref"]
        if not isinstance(name, str) or not name.strip() or name in observed:
            raise ValueError("SOURCE_PLATFORM_UNIT_ID_DUPLICATE_OR_MISSING")
        record = row["record"]
        if not isinstance(record, Mapping) or not record:
            raise ValueError("SOURCE_PLATFORM_UNIT_DATA_INVALID: " + name)
        observed.add(name)
        if name.startswith("resources_and_ui.displayed_state[") and str(side).upper() != "CLIENT":
            raise ValueError("SOURCE_PLATFORM_UNIT_SIDE_MISMATCH: " + name)
        method = "linkSourceRecord" + hashlib.sha256(name.encode()).hexdigest()[:20]
        units.append({
            "kind": "method",
            "name": method,
            "source_platform_record_ref": name,
            "source_platform_record": dict(record),
            "purpose": (
                "Implement the exact live Java resource/registry/presentation "
                "connection described by this one source-owned worksheet record: "
                + name + ". Use materialized content owner classes, verified APIs "
                "and real identifiers. Never implement only a log, local object "
                "or placeholder; this method runs during the feature initializer."
            ),
        })
    return units
