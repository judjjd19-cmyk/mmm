"""Host-side row identity after a fully assembled set of worksheet field pages.

This operates on complete records only. The transport's model-selected row
count is not proof that each row represents a distinct source requirement.
"""
from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from copy import deepcopy
from typing import Any


def compact_identical_completed_rows(
    concern: str,
    assembled_rows: Sequence[Mapping[str, Any]],
    page_results: Sequence[tuple[int, Mapping[str, Any]]],
    *,
    required_fields: Sequence[str],
) -> tuple[list[dict[str, Any]], list[tuple[int, dict[str, Any]]], int]:
    """Remove only exactly identical complete rows, preserving page alignment.

    Different records may legitimately share a source ID, trigger, evidence
    reference or field value. No single field is assumed to identify a record.
    If any row is incomplete, or projected pages do not align, fail closed.
    """
    count = len(assembled_rows)
    fields = set(required_fields)
    if not fields:
        raise ValueError("WORKSHEET_ROW_IDENTITY_FIELDS_REQUIRED")
    keep: list[int] = []
    seen: set[str] = set()
    for index, record in enumerate(assembled_rows):
        if not isinstance(record, Mapping) or not fields.issubset(record):
            raise ValueError(
                f"WORKSHEET_ROW_IDENTITY_INCOMPLETE: {concern}[{index}]"
            )
        identity = json.dumps(
            record, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )
        if identity not in seen:
            seen.add(identity)
            keep.append(index)
    compacted_pages: list[tuple[int, dict[str, Any]]] = []
    for page_index, value in page_results:
        if not isinstance(value, Mapping):
            raise ValueError("WORKSHEET_ROW_IDENTITY_PAGE_INVALID")
        page_rows = value.get(concern)
        if not isinstance(page_rows, list) or len(page_rows) != count:
            raise ValueError(
                f"WORKSHEET_ROW_IDENTITY_PAGE_DRIFT: {concern}"
            )
        compacted = deepcopy(dict(value))
        compacted[concern] = [deepcopy(page_rows[i]) for i in keep]
        compacted_pages.append((page_index, compacted))
    return (
        [deepcopy(dict(assembled_rows[i])) for i in keep],
        compacted_pages,
        count - len(keep),
    )

def semantic_repair_row_scope(
    rows: Sequence[Mapping[str, Any]], *,
    row_index: int, field: str,
    accepted_siblings: Sequence[Mapping[str, Any]],
    transport_bounds: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """Distinguish a host-owned row slot when legitimate rows share all edges.

    A distinct decoder draft is a locator, not evidence of source semantics.
    Fully duplicate rows remain ambiguous and cannot authorize new content.
    """
    if (row_index < 0 or row_index >= len(rows)
            or len(rows) != len(accepted_siblings)
            or not all(isinstance(row, Mapping) for row in rows)):
        raise ValueError("WORKSHEET_ROW_REPAIR_ADDRESS_INVALID")
    if len(rows) == 1:
        return {}
    def encode(obj):
        return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                          default=str, separators=(",", ":"))
    same = [
        index for index, sibling in enumerate(accepted_siblings)
        if index != row_index
        and encode(sibling) == encode(accepted_siblings[row_index])
    ]
    if not same:
        return {}
    current = rows[row_index].get(field)
    if not isinstance(current, str) or not current.strip():
        raise ValueError("WORKSHEET_ROW_REPAIR_AMBIGUOUS")
    if any(
        not isinstance(rows[index].get(field), str)
        or not rows[index][field].strip()
        or rows[index][field] == current
        for index in same
    ):
        raise ValueError("WORKSHEET_ROW_REPAIR_AMBIGUOUS")
    # A different clipped decoder prefix is NOT proof of a distinct
    # obligation. Require every competing row in the shared-edge group to
    # have an independently finished target before reauthoring this slot.
    # This allows the real 512/295-char production pair, but rejects four
    # equally truncated records with the same producer/consumer identities.
    cap = (transport_bounds or {}).get(field)
    if not isinstance(cap, int) or any(
        len(rows[index][field]) >= cap - 3 for index in same
    ):
        raise ValueError("WORKSHEET_ROW_REPAIR_AMBIGUOUS_PEER")
    return {
        "record_slot": row_index,
        "draft_locator_not_source_evidence": current[:120],
        "other_same_sibling_slots_not_source_evidence": [
            {"record_slot": index, "draft_locator": rows[index][field][:120]}
            for index in same
        ],
    }


def assert_repaired_row_is_distinct(
    rows: Sequence[Mapping[str, Any]], *,
    row_index: int, field: str, candidate: str,
) -> None:
    """Prevent a repair from silently making two complete records identical."""
    updated = {**rows[row_index], field: candidate}
    if any(index != row_index and updated == dict(other)
           for index, other in enumerate(rows)):
        raise ValueError("WORKSHEET_ROW_REPAIR_DUPLICATE_RESULT")
