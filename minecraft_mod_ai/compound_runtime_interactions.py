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


# Source timing is separate from a mutation. A named dispatch/detection
# observed during a daily tick is a sampled boundary, not permission to run
# its guarded effect unconditionally on each tick.
_ORDERED_SEQUENCE = re.compile(
    r",\s*and\s+(?:(?:a|the)\s+)?subsequent\s+|;\s*(?:then|subsequently)\s+",
    re.I)
_CLOCK_DETECTION = re.compile(
    r"^\s*(?:(?:on|when|upon)\s+)?[^.;,\n]{0,160}?"
    r"\b(?:event|dispatch|detection|transition|boundary)\b[^.;,\n]{0,80}?"
    r"\bduring\s+(?:each\s+|every\s+)?daily\s+"
    r"(?:[A-Za-z-]+\s+){0,3}(?:tick|detection|cycle|boundary|transition)\b",
    re.I)


def ordered_trigger_sequence(trigger):
    """Exact independent sequence coordinates; never split a mere guard."""
    text = str(trigger or "")
    cuts = list(_ORDERED_SEQUENCE.finditer(text))
    if len(cuts) != 1:
        return None
    cut = cuts[0]
    left, right = text[:cut.start()].strip(), text[cut.end():].strip()
    return (left, right) if left and right else None


def clock_unit(trigger):
    text = str(trigger or "")
    if ordered_trigger_sequence(text):
        return None
    if _CLOCK_DETECTION.match(text) and occurrence_family(text) is None:
        return "day"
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


def _transaction_spans(parts, intent):
    """Find where each activation introduces its own vocabulary in the source.

    A transaction can contain any number of sentences, guards and rollback
    steps. Keep their original text together until the next activation.
    Repeated references to an already introduced subject are not boundaries.
    """
    groups = [_source_anchors(part) for part in parts]
    distinct = [group - set().union(*groups[:i], *groups[i + 1:]) for i, group in enumerate(groups)]
    cuts = [0]
    seen = set()
    starts = [0, *(match.end() for match in re.finditer(r";\s*|(?<=[.!?])\s+", intent))]
    for start, end in zip(starts, [*starts[1:], len(intent)], strict=True):
        words = _source_anchors(intent[start:end])
        introduced = words - seen
        seen.update(words)
        owners = [i for i, anchors in enumerate(distinct) if introduced & anchors]
        if start == 0:
            if 0 not in owners:
                return None
        elif len(owners) == 1 and owners[0] >= len(cuts):
            if owners[0] != len(cuts):
                return None
            cuts.append(start)
    if len(cuts) != len(parts):
        return None
    return [intent[start:end].rstrip(" ;\r\n\t")
            for start, end in zip(cuts, [*cuts[1:], len(intent)], strict=True)]


def _parallel_transactions(row, parts, intent):
    if not all(occurrence_family(part) for part in parts):
        return None
    effects = _transaction_spans(parts, intent.strip())
    if effects is None:
        return None
    return [_project(row, trigger, effect, feedback=row.get("client_feedback", "") if i == 0 else "")
            for i, (trigger, effect) in enumerate(zip(parts, effects, strict=True))]


def _native_action_parts(row):
    trigger = str(row.get("trigger") or "")
    parts = [p.strip() for p in _ALTERNATIVE.split(trigger)]
    if len(parts) < 2:
        return None
    action = row.get("server_action")
    intent = action.get("intent", "") if isinstance(action, Mapping) else str(action or "")
    if not _ACTION_EFFECT.search(intent):
        return _parallel_transactions(row, parts, intent)
    return _labelled_native_actions(row, parts, intent)


def _labelled_native_actions(row, parts, intent):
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


# A list of explicit source activations may share an event family, but
# each target-specific transaction still has one owner. Match labelled
# effect slices to their original trigger clauses using distinct source
# anchors. Ambiguous alignment is never resolved by order alone.
_VIEW_ONLY = re.compile(
    r"^\s*(?:(?:the\s+)?(?:player|user)\s+)?"
    r"(?:opens?|views?)\b[^.;\n]{1,180}\bto\s+view\b", re.I)
_VIEW_MUTATION = re.compile(
    r"\b(?:consum\w*|deduct\w*|remov\w*|grant\w*|mutat\w*|destroy\w*|"
    r"spawn\w*|increment\w*|decrement\w*|transfer\w*|exchang\w*|"
    r"confirm\w*|submit\w*|crafts?|purchases?|buys?|sells?)\b", re.I)
_ANCHOR_STOP = {"the", "and", "with", "while", "from", "for", "that",
                "this", "player", "server", "client", "interaction", "event"}


def _source_anchors(text):
    from .player_action_modality import _forms
    text = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(text or ""))
    return {form for word in re.findall(r"[a-z][a-z0-9]{2,}", text.casefold())
            if word not in _ANCHOR_STOP for form in _forms(word)}


def _unique_max_matching(score_rows, candidate_ids):
    """Find a strictly unique maximum-weight positive bijection across native clauses."""
    from itertools import permutations
    if len(score_rows) != len(candidate_ids) or not candidate_ids or len(candidate_ids) > 7:
        return None
    best_weight, best_perm, ties = 0, None, 0
    for perm in permutations(candidate_ids):
        weights = [row.get(cid, 0) for row, cid in zip(score_rows, perm, strict=True)]
        if any(w <= 0 for w in weights):
            continue
        total = sum(weights)
        if total > best_weight:
            best_weight, best_perm, ties = total, perm, 1
        elif total == best_weight:
            ties += 1
    return best_perm if ties == 1 else None


def _match_view_heading(label_anchors, effect, native_distinct, view_distinct, used):
    if not view_distinct or _VIEW_MUTATION.search(effect):
        return None
    native_best = max((len(words & label_anchors) for words in native_distinct.values()), default=0)
    scores = {i: len(words & label_anchors) for i, words in view_distinct.items() if i not in used}
    best = max(scores.values(), default=0)
    winners = [i for i, score in scores.items() if score == best and score > native_best]
    return winners[0] if len(winners) == 1 else None


def _classify_labelled_headings(headings, intent, clauses, clocks, native_distinct, view_distinct):
    used, assigned, native_slots = set(), {}, []
    for index, heading in enumerate(headings):
        end = headings[index + 1].start() if index + 1 < len(headings) else len(intent)
        effect = intent[heading.start():end].strip()
        activation = heading["header"].strip().rstrip(":").strip()
        cadence = clock_unit(activation)
        if cadence:
            matching = [(i, clause) for i, clause in clocks if clock_unit(clause) == cadence]
            if len(matching) > 1 or (matching and matching[0][0] in used):
                return None
            if matching:
                used.add(matching[0][0])
                activation = matching[0][1]
            assigned[index] = (activation, effect, None)
            continue
        view_hit = _match_view_heading(_source_anchors(heading["label"]), effect, native_distinct, view_distinct, used)
        if view_hit is not None:
            used.add(view_hit)
            assigned[index] = (clauses[view_hit], effect, view_hit)
            continue
        eff_anchors = _source_anchors(effect)
        native_slots.append((index, effect, {i: len(words & eff_anchors) for i, words in native_distinct.items()}))
    return used, assigned, native_slots


def _labelled_stage_projection(row):
    # A semicolon-separated source list and a fully labelled effect list
    # are explicit coordinates, not permission to infer a new action.
    clauses = [part.strip() for part in str(row.get("trigger") or "").split(";")]
    if len(clauses) < 2 or not all(clauses):
        return None
    action = row["server_action"]
    intent = action.get("intent", "") if isinstance(action, Mapping) else str(action)
    headings = list(_ACTION_EFFECT.finditer(intent))
    if len(headings) < 2 or intent[:headings[0].start()].strip():
        return None
    native = [(i, clause) for i, clause in enumerate(clauses)
              if occurrence_family(clause)]
    clocks = [(i, clause) for i, clause in enumerate(clauses)
              if not occurrence_family(clause) and sampled_clock_trigger(clause)]
    views = [(i, clause) for i, clause in enumerate(clauses)
             if not occurrence_family(clause) and not sampled_clock_trigger(clause)]
    if not native or any(not _VIEW_ONLY.match(clause) or _VIEW_MUTATION.search(clause)
                         for _, clause in views):
        return None
    feedback = str(row.get("client_feedback") or "")
    if any(not (_source_anchors(clause) & _source_anchors(feedback)) for _, clause in views):
        return None
    native_anchors = {i: _source_anchors(clause) for i, clause in native}
    native_distinct = {i: words - set().union(*(other for j, other in native_anchors.items() if j != i))
                       for i, words in native_anchors.items()}
    all_anchors = {**native_anchors, **{i: _source_anchors(clause) for i, clause in views}}
    view_distinct = {i: all_anchors[i] - set().union(*(other for j, other in all_anchors.items() if j != i))
                     for i, _ in views}
    classified = _classify_labelled_headings(headings, intent, clauses, clocks, native_distinct, view_distinct)
    if classified is None:
        return None
    used, assigned, native_slots = classified
    perm = _unique_max_matching([row_scores for _, _, row_scores in native_slots], [i for i, _ in native])
    if perm is None:
        return None
    for (index, effect, _), clause_id in zip(native_slots, perm, strict=True):
        used.add(clause_id)
        assigned[index] = (clauses[clause_id], effect, clause_id)
    ordered = [assigned[i][2] for i in range(len(headings)) if assigned[i][2] is not None]
    if not {i for i, _ in (*native, *clocks)} <= used or ordered != sorted(ordered):
        return None
    result = [_project(row, assigned[i][0], assigned[i][1], feedback=feedback if i == 0 else "")
              for i in range(len(headings))]
    result.extend(_project(row, clause, clause, feedback="") for i, clause in views if i not in used)
    return result


def _compound_native_activation(trigger):
    sequence = ordered_trigger_sequence(trigger)
    if sequence:
        return bool(occurrence_family(sequence[0]) or sampled_clock_trigger(sequence[0]))
    parts = [part.strip() for part in str(trigger or "").split(";")]
    return sum(bool(occurrence_family(part) or sampled_clock_trigger(part))
               for part in parts) > 1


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
    labelled = _labelled_stage_projection(row)
    if labelled is not None:
        return labelled
    clock_parts = _project_clock_branches(row)
    # A failed whole-list alignment must not fall through to a partial
    # embedded-clock split: that would still leave multiple physical
    # transactions on the same callback. Existing exact labelled/clock
    # partitioners may proceed only if they actually separate that list.
    result = []
    for item in clock_parts:
        native_parts = _native_action_parts(item)
        if not native_parts and len(clock_parts) == 1 and _compound_native_activation(row.get("trigger")):
            return [row]
        for part in native_parts or [item]:
            result.extend(_project_native_effects(part))
    return result


def project_runtime_interactions(rows):
    return [part for row in rows for part in project_runtime_interaction(row)]


def compatible_runtime_behavior(row, family):
    if (explicit_compound_trigger(row.get("trigger")) is not None
            or _compound_native_activation(row.get("trigger"))):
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
    if (explicit_compound_trigger(behavior.get("trigger")) is not None
            or _compound_native_activation(behavior.get("trigger"))):
        return []
    if not sampled_clock_trigger(behavior.get("trigger")):
        return None
    return [row for row in candidates if runtime_interaction_event_matches(behavior, row)]


def select_occurrence_candidates(behavior, candidates):
    clock = source_clock_candidates(behavior, candidates)
    if clock is not None:
        return clock
    return compatible_inspected_events(behavior, candidates)
