"""Record cardinality is semantic, not a function of source text length.

Exact counts use the same numeric transport as other planner integers.
Source-scoped work progresses by uncovered obligations. Neither the length
of the original request nor an unrelated number in it is a work ceiling.
"""
from __future__ import annotations


def source_record_count_schema() -> dict:
    """Use the shared integer codec for worksheets with exact page counts."""
    return {"type": "integer", "minimum": 0}


def validate_source_record_total(
    original_source: str, proposed_additional: int, *,
    existing_count: int = 0,
) -> int:
    if not isinstance(original_source, str) or not original_source.strip():
        raise ValueError("SOURCE_RECORD_WORK_ORIGINAL_SOURCE_REQUIRED")
    if (type(proposed_additional) is not int or proposed_additional < 0
            or type(existing_count) is not int or existing_count < 0):
        raise ValueError("SOURCE_RECORD_COUNT_INVALID")
    return proposed_additional
