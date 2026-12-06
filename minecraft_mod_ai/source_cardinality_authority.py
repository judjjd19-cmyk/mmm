"""Record cardinality is semantic, not a function of source text length.

The model chooses a finite total. The caller pages that total, tracks accepted
row identities, and applies its actual execution budget. Neither the length
of the original request nor an unrelated number in it is a work ceiling.
"""
from __future__ import annotations

from .token_budgeted_text import token_budgeted_text


def source_record_count_schema() -> dict:
    # Decimal transport, with no fixed digit limit. The request token budget
    # bounds the wire representation, not the feature's semantic cardinality.
    return token_budgeted_text(
        {"type": "string", "pattern": r"^(0|[1-9][0-9]*)$"},
        allow_pattern=True,
    )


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
