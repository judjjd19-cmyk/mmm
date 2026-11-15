"""Verified cyclic clock-boundary source contract, independent of any game domain.

This controls type, period and unit semantics for scheduled game-time
occurrences. The authored schedule is still gameplay-unverified; it may only
be used with a separately bound actual world-clock receiver. No world-time
literals, implicit seasons, or schema-shaped data are fabricated by the host.
"""
from __future__ import annotations

from collections.abc import Mapping

from .host_rule_observation import is_world_clock_trigger
from .host_rule_provenance import observation_words

CLOCK_SCHEDULE_CONTRACT = "mmm/cyclic-clock-boundaries-v1"
MAX_CLOCK_TICKS = 2**63 - 1

CLOCK_SCHEDULE_SCHEMA = {
    "type": "object",
    "properties": {
        "cycle_ticks": {
            "type": "integer", "minimum": 1, "maximum": MAX_CLOCK_TICKS,
        },
        "start_offsets": {
            "type": "array", "minItems": 1, "maxItems": 32,
            "items": {
                "type": "integer", "minimum": 0, "maximum": MAX_CLOCK_TICKS,
            },
        },
    },
    "required": ["cycle_ticks", "start_offsets"],
    "additionalProperties": False,
}


def _concept_words(value):
    words = observation_words(value)
    # Identifier plurals are not distinct semantic clock units.
    return {word[:-1] if word.endswith("s") and len(word) > 3 else word
            for word in words}


def is_clock_boundary_source(behavior, source_name):
    """Select only a declared, authored boundary schedule for a clock trigger."""
    if not is_world_clock_trigger(behavior):
        return False
    if source_name not in (behavior.get("runtime_state_reads") or ()):
        return False
    source = _concept_words(source_name)
    trigger = _concept_words(behavior.get("trigger", ""))
    # A named schedule/time source is not necessarily a transition
    # boundary. Only use the recurrence contract when BOTH the source
    # and original occurrence specifically identify a start/crossing.
    boundary = {"start", "boundary", "begin", "offset"}
    return (bool(source & {"time", "tick", "clock"})
            and bool(source & boundary)
            and bool(trigger & boundary))


def materialize_clock_schedule(row, required_java_type=None):
    """Validate a complete tick-cycle policy before giving it a Java ABI."""
    if required_java_type not in (None, "java.util.Map"):
        raise ValueError("SOURCE_RUNTIME_CLOCK_SCHEDULE_TYPE_MISMATCH")
    if not isinstance(row, Mapping) or set(row) != {"cycle_ticks", "start_offsets"}:
        raise ValueError("SOURCE_RUNTIME_CLOCK_SCHEDULE_SHAPE_INVALID")
    cycle = row["cycle_ticks"]
    starts = row["start_offsets"]
    if type(cycle) is not int or not 1 <= cycle <= MAX_CLOCK_TICKS:
        raise ValueError("SOURCE_RUNTIME_CLOCK_SCHEDULE_CYCLE_INVALID")
    if not isinstance(starts, list) or not 1 <= len(starts) <= 32:
        raise ValueError("SOURCE_RUNTIME_CLOCK_SCHEDULE_STARTS_INVALID")
    if any(type(x) is not int or x < 0 or x >= cycle for x in starts):
        raise ValueError("SOURCE_RUNTIME_CLOCK_SCHEDULE_STARTS_INVALID")
    if starts[0] != 0 or any(a >= b for a, b in zip(starts, starts[1:])):
        raise ValueError("SOURCE_RUNTIME_CLOCK_SCHEDULE_ORDER_INVALID")
    # The values are chosen for the original feature and remain unverified until
    # an in-world test; they are not claimed to be discovered native constants.
    from .source_runtime_values import _java_literal
    document = {"cycle_ticks": cycle, "start_offsets": starts}
    return {
        "java_type": "java.util.Map",
        "expression": _java_literal(document),
        "provenance": "model_authored_configuration_unverified",
        "key_types": {"cycle_ticks": "long",
                      "start_offsets": "java.util.List"},
        "item_types": [],
        "source_contract": CLOCK_SCHEDULE_CONTRACT,
    }


def lower_clock_boundary_predicate(behavior, runtime_inputs):
    """Compile a recurrence from exactly one world time and one typed schedule.

    Every source must be connected to a generated/inspected callback input.
    A generic boolean call, arbitrary time threshold or list nonemptiness
    cannot stand in for the original scheduled occurrence.
    """
    if not is_world_clock_trigger(behavior):
        return None
    schedules = [row for row in runtime_inputs
                 if row.get("source_contract") == CLOCK_SCHEDULE_CONTRACT]
    if not schedules:
        return None
    times = [row for row in runtime_inputs
             if row.get("type") == "long"
             and {"time"} <= _concept_words(row.get("observation", ""))
             and _concept_words(row.get("observation", ""))
             <= _concept_words(behavior.get("trigger", ""))]
    if (len(schedules) != 1 or len(times) != 1
            or schedules[0].get("type") != "java.util.Map"
            or not all(isinstance(row.get("name"), str) and
                       row["name"].isidentifier() for row in [*schedules, *times])):
        raise ValueError("CALLBACK_CLOCK_SCHEDULE_SOURCE_MISSING_OR_AMBIGUOUS")
    schedule = schedules[0]["name"]
    now = times[0]["name"]
    period = "((java.lang.Number) " + schedule + '.get("cycle_ticks")).longValue()'
    starts = "((java.util.List<?>) " + schedule + '.get("start_offsets"))'
    phase = "java.lang.Math.floorMod(" + now + ", " + period + ")"
    return starts + ".contains(java.lang.Long.valueOf(" + phase + "))"
