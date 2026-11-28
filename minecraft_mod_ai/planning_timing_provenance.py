"""Source-only provenance for temporal gameplay rules in generated worksheets.

Duration constraints are gameplay mechanics. Previous model-authored worksheet
rows must not count as user authority, or one invented cooldown contaminates all
downstream pages.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

_DURATION = re.compile(
    r"(?<![A-Za-z0-9])\d+(?:\.\d+)?\s*"
    r"(?:milliseconds?|msecs?|ms|seconds?|secs?|s|minutes?|mins?|min|"
    r"hours?|hrs?|hr|h|ticks?|초|분|시간|틱)(?![A-Za-z])",
    re.IGNORECASE,
)
_TIMING_INTENT = re.compile(
    r"cool[\s-]?down|interval|delay|timer|wait\s+time|"
    r"쿨\s*타임|쿨\s*다운|재사용\s*대기|재사용|대기\s*시간|"
    r"시간\s*제한|시간\s*간격|공격\s*간격|주기|딜레이|타이머",
    re.IGNORECASE,
)
_CONTEXT_PREFIX = "Original request (context; do not author neighboring features):\n"
_CONTEXT_BOUNDARY = "\n\nACTIVE REQUEST FEATURE:\n"


def original_request_only(prompt: str) -> str:
    """Never interpret model-authored prerequisites as an original user request."""
    text = str(prompt or "")
    if text.startswith(_CONTEXT_PREFIX) and _CONTEXT_BOUNDARY in text:
        return text[len(_CONTEXT_PREFIX):text.index(_CONTEXT_BOUNDARY)]
    return text


def original_request_has_timing(prompt: str) -> bool:
    original = original_request_only(prompt)
    return bool(_DURATION.search(original) or _TIMING_INTENT.search(original))


def invented_numeric_timing_fields(
    prompt: str,
    *,
    section: str,
    concern: str,
    value: Any,
) -> tuple[str, ...]:
    """Reject invented literal durations before downstream prompts inherit them.

    We do not guess a semantic conversion between units. This guard handles the
    unambiguous case: the original user request contains NO numerical duration
    anywhere, while the generated timing concern introduces one.
    """
    timing = (section, concern) == ("behavior_contract", "ordering_and_timing")
    ui_action = (section, concern) == ("resources_and_ui", "interactions")
    if not timing and not ui_action:
        return ()
    if _DURATION.search(original_request_only(prompt)):
        return ()
    if not isinstance(value, Mapping):
        return ()
    rows = value.get(concern, ())
    if not isinstance(rows, list):
        return ()
    problems = []
    for index, row in enumerate(rows):
        if not isinstance(row, Mapping):
            continue
        for field, item in row.items():
            if ui_action:
                if field != "server_action":
                    continue
                if isinstance(item, Mapping):
                    item = item.get("intent")
            if isinstance(item, str) and _DURATION.search(item):
                problems.append(
                    f"{concern}[{index}].{field}: UNREQUESTED_NUMERIC_TIMING"
                )
    return tuple(problems)
