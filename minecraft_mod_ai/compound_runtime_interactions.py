"""Project explicit independent activations without editing the approved worksheet.

A physical action and an explicit recurring world-clock boundary cannot share
one callback. Only exact source clauses are projected. The original record
remains the authority for all text and runtime ownership references.
"""
from __future__ import annotations

import re
from copy import deepcopy
from collections.abc import Mapping

from .source_occurrence_integrity import (
    compatible_inspected_events, inspected_state_ticks, occurrence_family,
)

# This grammar describes clock occurrence modality, not gameplay names.
_CLOCK = re.compile(
    r"^\s*(?:(?:on|at|when|upon)\s+)?(?:(?:each|every|the|a|an|new|next)\s+)*"
    r"(?:(?:in[- ]game|game[- ]time|world)\s+)?"
    r"(?P<unit>tick|second|minute|hour|day|week|month|season|year)s?\s+"
    r"(?:transition|boundary|change|start|end|advance)(?:s|d)?\b", re.I)
_REPEATED_TICK = re.compile(r"^\s*(?:on\s+)?(?:each|every)\s+(?:server[- ]world|world|in[- ]game)\s+tick\b", re.I)
_ALTERNATIVE = re.compile(r"(?:,\s*|;\s*|\s+)(?:or|and)\s+|;\s*", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+|\n+")
_FEEDBACK_ACTIVATION = re.compile(
    r"^\s*(?:(?:when|on)\s+)?(?:(?:the )?(?:player|user)\s+|"
    r"(?:right[- ]clicking|breaking|mining|harvesting|interacting)\s+)", re.I)
_SERVER_EFFECT = re.compile(r"^\s*(?:the )?server\s+\w+", re.I)
_WORLD_TICKS = frozenset({
    "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents#END_WORLD_TICK",
    "net.fabricmc.fabric.api.event.lifecycle.v1.ServerTickEvents#END_LEVEL_TICK",
})


def clock_unit(trigger):
    text = str(trigger or "")
    match = _CLOCK.match(text)
    if match:
        return match["unit"].casefold()
    return "tick" if _REPEATED_TICK.match(text) else None


def sampled_clock_trigger(trigger):
    return clock_unit(trigger) is not None


def runtime_occurrence_family(record):
    trigger = record.get("trigger") if isinstance(record, Mapping) else record
    return "sampled_world_clock" if sampled_clock_trigger(trigger) else occurrence_family(record)


def explicit_compound_trigger(trigger):
    """Return literal branches only for distinct physical and sampled activations."""
    text = str(trigger or "")
    matches = []
    for cut in _ALTERNATIVE.finditer(text):
        left, right = text[:cut.start()].strip(), text[cut.end():].strip()
        if occurrence_family(left) and sampled_clock_trigger(right):
            matches.append((left, right))
    return matches[0] if len(matches) == 1 else None


def _intent_parts(intent):
    # An explicit timed effect starts a new occurrence. Do not split decimal
    # values, semicolon-separated steps of an atomic transaction, or guards.
    starts = [cut for cut in _SENTENCE.finditer(intent)
              if sampled_clock_trigger(intent[cut.end():])]
    if len(starts) != 1 or sampled_clock_trigger(intent):
        return None
    boundary = starts[0]
    return intent[:boundary.start()], intent[boundary.end():]


def _project(row, trigger, intent, *, feedback):
    result = deepcopy(row)
    result["trigger"] = trigger
    action = row["server_action"]
    result["server_action"] = {**action, "intent": intent} if isinstance(action, Mapping) else intent
    result["client_feedback"] = feedback
    return result


def _embedded_server_occurrence(sentence):
    trigger, colon, effect = sentence.partition(":")
    if (not colon or not _FEEDBACK_ACTIVATION.match(trigger)
            or not occurrence_family(trigger) or not _SERVER_EFFECT.match(effect)):
        return None
    return trigger.strip(), effect.strip()


def _project_feedback(row):
    """An explicit server action is not mere client feedback or decoration."""
    text = str(row.get("client_feedback") or "")
    parts, rest = [], []
    for sentence in _SENTENCE.split(text):
        embedded = _embedded_server_occurrence(sentence)
        if embedded is None or embedded[0] == row.get("trigger"):
            rest.append(sentence)
        else:
            parts.append(_project(row, *embedded, feedback=""))
    if not parts:
        return [row]
    return [{**row, "client_feedback": " ".join(rest)}, *parts]


def _project_clock_branches(row):
    """Separate only explicitly sourced, independently executable boundaries.

    Do not move typed client arguments into a sampled world callback. If the
    text cannot be split without guessing, retain the original for semantic
    repair; the compound-hook filter will not certify it as a single event.
    """
    branches = explicit_compound_trigger(row.get("trigger"))
    action = row.get("server_action")
    if branches is None or not isinstance(action, (str, Mapping)):
        return [row]
    if isinstance(action, Mapping) and action.get("inputs"):
        return [row]
    intent = action.get("intent", "") if isinstance(action, Mapping) else action
    effects = _intent_parts(intent)
    if effects is None or clock_unit(branches[1]) != clock_unit(effects[1]):
        return [row]
    return [_project(row, branches[0], effects[0], feedback=row.get("client_feedback", "")),
            _project(row, branches[1], effects[1], feedback="")]


def project_runtime_interaction(row):
    action = row.get("server_action")
    if (not occurrence_family(row) or "source_interaction_partition" in row
            or not isinstance(action, (str, Mapping))
            or (isinstance(action, Mapping) and action.get("inputs"))):
        return [row]
    clock_parts = _project_clock_branches(row)
    return [part for item in clock_parts for part in _project_feedback(item)]


def project_runtime_interactions(rows):
    return [part for row in rows for part in project_runtime_interaction(row)]


def compatible_runtime_behavior(row, family):
    if explicit_compound_trigger(row.get("trigger")) is not None:
        return False
    actual = runtime_occurrence_family(row)
    if family == "sampled_world_clock":
        return actual == family
    return actual in (None, family)


def runtime_interaction_event_matches(record, event):
    from .source_occurrence_integrity import inspected_event_matches_original
    if runtime_occurrence_family(record) != "sampled_world_clock":
        return inspected_event_matches_original(record, event)
    if isinstance(event, Mapping):
        return event.get("event_id") in _WORLD_TICKS and "world_state" in inspected_state_ticks([event])
    return event in _WORLD_TICKS


def source_clock_candidates(behavior, candidates):
    """None means the existing native selector owns this occurrence."""
    if explicit_compound_trigger(behavior.get("trigger")) is not None:
        return []
    if not sampled_clock_trigger(behavior.get("trigger")):
        return None
    return [row for row in candidates if runtime_interaction_event_matches(behavior, row)]


def select_occurrence_candidates(behavior, candidates):
    clock = source_clock_candidates(behavior, candidates)
    if clock is not None:
        return clock
    return compatible_inspected_events(behavior, candidates)
