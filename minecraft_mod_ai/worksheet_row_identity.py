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
