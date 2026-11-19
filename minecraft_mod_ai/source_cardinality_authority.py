"""Finite work authorization derived from the original feature source.

Models can propose missing worksheet rows, but they must never authorize an
unbounded number of generation jobs. The source's explicit scope is an upper
bound on independently requested records. Broad requests beyond the bounded
single-feature envelope must be partitioned into separate source-owned work.
"""
from __future__ import annotations

import re
from .execution_contract_policy import PLANNER_CONCERN_MAX_RECORDS

_MAX_SINGLE_CONCERN_RECORDS = 1024


def source_owned_record_limit(original_source: str) -> int:
    if not isinstance(original_source, str) or not original_source.strip():
        raise ValueError("SOURCE_RECORD_WORK_ORIGINAL_SOURCE_REQUIRED")
    # Unicode words cover Korean as well as English without silently equating
    # token count to the model's own estimated number of implementations.
    tokens = re.findall(r"[^\\W_]+", original_source, re.UNICODE)
    numeric = [
        int(token) for token in tokens
        if token.isdecimal() and len(token) <= 6
    ]
    explicit = max((n for n in numeric if n <= _MAX_SINGLE_CONCERN_RECORDS),
                   default=0)
    # Use a generous upper bound for the text's independently describable
    # concepts, not a mandatory target to fill. This is only a safety limit.
    return min(_MAX_SINGLE_CONCERN_RECORDS, max(
        PLANNER_CONCERN_MAX_RECORDS, len(tokens) * 2, explicit))


def validate_source_record_total(
    original_source: str, proposed_additional: int, *,
    existing_count: int = 0,
) -> int:
    limit = source_owned_record_limit(original_source)
    if (type(proposed_additional) is not int or proposed_additional < 0
            or type(existing_count) is not int or existing_count < 0
            or existing_count + proposed_additional > limit):
        raise ValueError(
            "SOURCE_RECORD_WORK_EXCEEDS_ORIGINAL_SOURCE: "
            + str(existing_count) + "+" + str(proposed_additional)
            + " > " + str(limit))
    return proposed_additional
