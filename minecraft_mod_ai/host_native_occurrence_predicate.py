"""Deterministic predicate for an already-observed *exact* native occurrence.

The listener executing is itself evidence that a generic physical event
happened. This does not prove resource type, inventory/state, prerequisites,
or any eventual effect. Those need independent source-backed observers.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence

from .source_occurrence_integrity import (
    inspected_event_matches_original, occurrence_family,
)

# These generic statements do not encode an additional resource selector.
_GENERIC_BLOCK_BREAK = re.compile(
    r"^(?:(?:when|after|on)\s+)?(?:(?:the\s+)?(?:player|user)\s+)"
    r"(?:mines?|breaks?|broke|harvests?)\s+(?:(?:a|the|any)\s+)?"
    r"(?:blocks?|블록)\s*$", re.I,
)
_KOREAN_GENERIC_BREAK = re.compile(
    r"^(?:플레이어|사용자)(?:가|는)\s*(?:블록(?:을|를)\s*)?"
    r"(?:채굴|파괴|부순다|캔다)(?:한다)?\s*$"
)


def exact_native_occurrence_predicate(behavior: Mapping, event: Mapping) -> str | None:
    """Use `true` ONLY when the callback alone proves the full trigger.

    Never pick arbitrary boolean getters like isLocalPlayer() or canFreeze()
    to prove a block-break callback. Do not skip additional predicates.
    """
    if occurrence_family(behavior) != "block_break":
        return None
    if not inspected_event_matches_original(behavior, event):
        return None
    if not str(event.get("event_field") or "").casefold() == "after":
        return None
    if any(behavior.get(name) for name in (
        "conditions", "preconditions", "guards", "state_reads",
        "runtime_state_reads", "state_writes", "runtime_state_writes",
    )):
        return None
    trigger = str(behavior.get("trigger") or "").strip().rstrip(".。")
    if _GENERIC_BLOCK_BREAK.fullmatch(trigger) or _KOREAN_GENERIC_BREAK.fullmatch(trigger):
        return "true"
    return None


def predicate_from_scoped_messages(messages: Sequence[Mapping], frame: Mapping) -> str | None:
    behavior = frame.get("host_behavior_contract") or {}
    if not isinstance(behavior, Mapping):
        return None
    for message in reversed(tuple(messages)):
        if message.get("role") != "user":
            continue
        try:
            row = json.loads(message.get("content") or "{}")
        except (ValueError, TypeError):
            continue
        if not isinstance(row, Mapping):
            continue
        selected = row.get("verified_event_callback")
        if isinstance(selected, Mapping):
            return exact_native_occurrence_predicate(behavior, selected)
    return None
