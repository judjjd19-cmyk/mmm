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
    tokens = re.findall(r"[^\W_]+", original_source, re.UNICODE)
    # A bare number in the original source is NOT a requested record count.
    # It may be a time, reward, item durability, serial number or game version.
    # The old max(numeric) gate let an unrelated "serial number 900" authorize
    # hundreds of 9B plan completions for a ONE-item request.
    # A large enumerated workload needs separately proven source-owned records
    # (or a partition into independently bounded requirements); a free-text
    # numeral cannot expand this per-concern authoring budget.
    return min(_MAX_SINGLE_CONCERN_RECORDS, max(
        PLANNER_CONCERN_MAX_RECORDS, len(tokens) * 2))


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
