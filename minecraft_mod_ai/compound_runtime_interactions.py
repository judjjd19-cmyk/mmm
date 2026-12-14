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
_DAILY_TICK = re.compile(
    r"^\s*(?:(?:on|at|when|upon)\s+)?"
    r"(?:(?:each\s+)?daily\s+(?:tick|boundary|cycle|transition)"
    r"|(?:each|every)\s+(?:in[- ]game|game|world)\s+day(?:\s+(?:tick|cycle|boundary|transition))?"
    r"|once\s+per\s+(?:in[- ]game|game|world)\s+day)\b", re.I)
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


def _tick_clock_unit(text):
    if _DAILY_TICK.match(text):
        return "day"
    return "tick" if _REPEATED_TICK.match(text) else None


def clock_unit(trigger):
    text = str(trigger or "")
    match = _CLOCK.match(text)
    if match:
        return match["unit"].casefold()
    return _tick_clock_unit(text)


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


# Labelled independent native actions are explicit source coordinates. Split
# only if each alternative has its own distinct activation and exactly one
# correspondingly labelled complete effect segment, in the same order.
_ACTION_LABEL = re.compile(r"\(\s*([A-Za-z][A-Za-z0-9_ -]{0,48})\s+action\s*\)\s*$", re.I)
_ACTION_EFFECT = re.compile(
    r"(?:^|(?<=[.!?])\s+|\n+)(?P<header>On\s+"
    r"(?P<label>[A-Za-z][A-Za-z0-9_ -]{0,48})\s*:\s*)", re.I)


def _label_identity(label):
    return " ".join(re.split(r"[\s_-]+", label.casefold().strip()))


def _native_action_parts(row):
    trigger = str(row.get("trigger") or "")
    parts = [p.strip() for p in _ALTERNATIVE.split(trigger)]
    if len(parts) < 2:
        return None
    labels, families = [], []
    for part in parts:
        match = _ACTION_LABEL.search(part)
        family = occurrence_family(part)
        if match is None or family is None:
            return None
        labels.append(_label_identity(match[1]))
        families.append(family)
    if len(set(labels)) != len(labels) or len(set(families)) < 2:
        return None
    action = row.get("server_action")
    intent = action.get("intent", "") if isinstance(action, Mapping) else str(action or "")
    matches = list(_ACTION_EFFECT.finditer(intent))
    if (len(matches) != len(parts) or intent[:matches[0].start()].strip()
            or [_label_identity(m["label"]) for m in matches] != labels):
        return None
    effects = [intent[m.start():matches[i+1].start() if i+1 < len(matches) else len(intent)].strip()
               for i, m in enumerate(matches)]
    # The full effect slices, including every guard and rollback, stay on
    # the corresponding occurrence. Never duplicate a transaction.
    return [_project(row, part, effect, feedback=row.get("client_feedback", ""))
            for part, effect in zip(parts, effects, strict=True)]


def _project_native_effects(part):
    result = []
    from .source_activation_boundaries import embedded_native_slices
    action = part["server_action"]
    intent = action.get("intent", "") if isinstance(action, Mapping) else action
    slices = embedded_native_slices(intent, occurrence_family, clock_unit)
    if slices is None:
        return list(_project_feedback(part))
    for activation, effect in slices:
        projected = _project(part, activation or part["trigger"], effect,
                             feedback=part.get("client_feedback", "") if activation is None else "")
        result.extend(_project_feedback(projected))
    return result


def project_runtime_interaction(row):
    action = row.get("server_action")
    if (not occurrence_family(row) or "source_interaction_partition" in row
            or not isinstance(action, (str, Mapping))
            or (isinstance(action, Mapping) and action.get("inputs"))):
        return [row]
    clock_parts = _project_clock_branches(row)
    result = []
    for item in clock_parts:
        native_parts = _native_action_parts(item)
        for part in native_parts or [item]:
            result.extend(_project_native_effects(part))
    return result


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
