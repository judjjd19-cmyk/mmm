"""Encode finite set selection as an exact host-owned model object.

The persisted representation remains the original canonical ordered list.
The model never chooses an array cardinality or repeats an identifier.
Every candidate receives one required boolean port on a closed object;
the same grammar applies to empty, singleton and multi-owner selections.
Do not permit host-only JSON Schema keywords on this transport.
"""
from __future__ import annotations

from collections.abc import Mapping


def _candidate_ids(candidates):
    if isinstance(candidates, (str, bytes, bytearray)):
        raise ValueError("MODEL_SELECTION_CATALOG_INVALID")
    ids = tuple(candidates)
    if any(not isinstance(key, str) or not key for key in ids) or len(ids) != len(set(ids)):
        raise ValueError("MODEL_SELECTION_CATALOG_INVALID")
    return ids


def membership_schema(candidates):
    """Closed finite selection; each identity appears exactly once in the schema."""
    ids = _candidate_ids(candidates)
    return {"type": "object",
            "properties": {key: {"type": "boolean"} for key in ids},
            "required": list(ids),
            "additionalProperties": False}


def selected_members(candidates, answer):
    """Convert the exact typed ports to the caller's canonical list order."""
    ids = _candidate_ids(candidates)
    if (not isinstance(answer, Mapping) or set(answer) != set(ids)
            or any(type(answer[key]) is not bool for key in ids)):
        raise ValueError("MODEL_SELECTION_PORTS_INVALID")
    return [key for key in ids if answer[key]]
