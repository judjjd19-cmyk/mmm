"""Host-owned evidence for periodic registry projections.

This module deliberately has no game-feature names or model transport. It
recognizes an explicit recurring time dimension in a canonical source record
or original behavior, and requires that same dimension in the occurrence.
A registry's existence plus a callable clock alone is not sufficient.
"""
from __future__ import annotations

import re
from collections.abc import Mapping

# These are time units, not names of gameplay systems or items.
_TIME_UNITS = frozenset({
    "tick", "second", "minute", "hour", "day", "week", "month",
    "season", "year", "cycle", "period", "interval", "phase",
})
_ABSTRACT_UNITS = frozenset({"cycle", "period", "interval", "phase"})
_CLOCK_QUALIFIERS = frozenset({"time", "clock", "tick", "timed", "temporal", "periodic"})
_REPETITION = frozenset({"each", "every", "per", "successive", "recurring", "repeated"})
_NON_DOMAIN = frozenset({
    "available", "availability", "unlocked", "eligible", "active", "list",
    "set", "map", "registry", "registries", "data", "table", "collection",
    "values", "value", "entries", "entry", "items", "item", "contents",
    "content", "state", "runtime", "current", "actual", "the", "of", "a",
    "an", "and", "get", "read", "has", "is", "can",
})


def words(value):
    # Split camel-case as well as registry constant names. Match complete
    # logical words, never prefixes or arbitrary substrings of identifiers.
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(value or ""))
    return re.findall(r"[a-z]+", text.casefold())


def _singular(word):
    if word.endswith("ies") and len(word) > 3:
        return word[:-3] + "y"
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def domain_words(value):
    return {_singular(word) for word in words(value)
            if word not in _NON_DOMAIN and len(word) > 2}


def registry_matches(source_name, record):
    wanted = domain_words(source_name)
    declared = domain_words(" ".join(str(record.get(key) or "")
                             for key in ("identifier", "purpose", "kind")))
    return bool(wanted) and wanted <= declared


def field_matches(source_name, field):
    wanted = domain_words(source_name)
    owner = str(field.get("owner") or "").rsplit(".", 1)[-1]
    return bool(wanted) and wanted <= domain_words(
        owner + " " + str(field.get("name") or ""))


def _recurring_units(value):
    tokens = words(value)
    result = set()
    for index, word in enumerate(tokens):
        unit = _singular(word)
        if unit not in _TIME_UNITS:
            continue
        # A discrete recurrence must be explicitly declared; a clock getter
        # being available does not turn an inventory or UI into a schedule.
        preceding = set(tokens[max(0, index - 4):index])
        if not preceding & _REPETITION:
            continue
        if unit in _ABSTRACT_UNITS and not preceding & _CLOCK_QUALIFIERS:
            continue
        result.add(unit)
    return result


def recurrence_evidence(behavior, registry):
    """Return a reproducible source-bound time dimension, or no clock route."""
    trigger = str(behavior.get("trigger") or "")
    occurred = {_singular(word) for word in words(trigger)} & _TIME_UNITS
    if not occurred:
        return None
    texts = {
        "registry_purpose": str(registry.get("purpose") or ""),
        "original_source": str(behavior.get("source_quote") or ""),
        "behavior_intent": str(behavior.get("intent") or ""),
        "behavior_effects": str(behavior.get("effects") or ""),
    }
    matches = {label: sorted(_recurring_units(text) & occurred)
               for label, text in texts.items()}
    all_units = {unit for units in matches.values() for unit in units}
    # Distinct simultaneous time dimensions require a richer producer than
    # this simple one-dimensional periodic backend. Do not guess one.
    if len(all_units) != 1:
        return None
    return {"unit": next(iter(all_units)), "trigger": trigger,
            "sources": {label: texts[label] for label, units in matches.items()
                        if units}}


def distinct_phase_membership_required(recurrence):
    """Preserve an explicit per-phase distinction in the approved source."""
    unit = recurrence.get("unit")
    if unit not in _TIME_UNITS:
        return False
    sources = recurrence.get("sources") or {}
    if not isinstance(sources, Mapping):
        raise ValueError("CLOCK_REGISTRY_RECURRENCE_EVIDENCE_INVALID")
    phase = re.compile(r"\b(?:each|every|per|successive) (?:game time |in game )?" + unit + r"s?\b")
    group = re.compile(r"\b(?:distinct|different|unique) (?:[a-z]+ ){0,2}"
                       r"(?:sets?|groups?|lists?|collections?|memberships?)\b")
    return any(phase.search(text) and group.search(text)
               for source in sources.values() if isinstance(source, str)
               for clause in re.split(r"[.;!?\n]", source)
               if (text := " ".join(words(clause))))


def clock_boundary_trigger(trigger):
    """Recognize an explicit game-time boundary without dropping other clauses."""
    text = " ".join(words(trigger))
    return bool(re.fullmatch(
        r"(?:(?:when|once) )?(?:the )?game time (?:reaches|hits|crosses) "
        r"(?:(?:the )?(?:start|end|beginning) of (?:a |an |the )?"
        r"(?:(?:new|next|current) )?(?:" + "|".join(sorted(_TIME_UNITS)) + r")|"
        r"(?:the )?(?:configured )?(?:threshold|boundary))", text,
    ))


def clock_projection_trigger(trigger, unit):
    """Every alternative must describe the same clock boundary for this projection."""
    if unit not in _TIME_UNITS:
        return False
    noun = r"(?:the |a |an )?(?:(?:current|new|next) )?(?:(?:game time|in game|time) )?" + unit
    boundary = re.compile(r"(?:when )?(?:" + noun
                          + r" (?:changes|starts|begins|ends|advances)"
                            r"|(?:the )?players? enters? " + noun + r")")
    parts = re.split(r"\s+(?:or|또는)\s+|\s*\|\|\s*", str(trigger or ""), flags=re.I)
    return all(boundary.fullmatch(" ".join(words(part))) for part in parts)


def collection_type(source_name, required_type):
    if required_type in {"java.util.List", "java.util.Set"}:
        return required_type
    if required_type is not None:
        return None
    # An explicit collection ABI in the declared value identity is not a
    # semantic classification by a model. Leave ambiguous shapes to selection.
    tokens = words(source_name)
    if tokens and tokens[-1] == "list":
        return "java.util.List"
    if tokens and tokens[-1] == "set":
        return "java.util.Set"
    return None
