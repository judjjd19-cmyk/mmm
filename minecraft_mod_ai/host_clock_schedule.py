"""Compile typed cyclic time contracts without parsing prompt terminology."""
from __future__ import annotations
from collections.abc import Mapping
from .token_budgeted_text import token_budgeted_array

CLOCK_SCHEDULE_CONTRACT = "mmm/cyclic-clock-boundaries-v1"
MAX_CLOCK_TICKS = 2**63 - 1
CLOCK_SCHEDULE_SCHEMA = {
    "type": "object",
    "properties": {
        "cycle_ticks": {"type": "integer", "minimum": 1, "maximum": MAX_CLOCK_TICKS},
        "start_offsets": token_budgeted_array(
            {"type": "integer", "minimum": 0, "maximum": MAX_CLOCK_TICKS}, min_items=1),
    },
    "required": ["cycle_ticks", "start_offsets"],
    "additionalProperties": False,
}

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
    if not isinstance(starts, list) or not starts:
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


def clock_schedule_sources(runtime_inputs):
    """Recognize a typed producer contract, never an identifier or trigger."""
    return [row for row in runtime_inputs
            if row.get("source_contract") == CLOCK_SCHEDULE_CONTRACT]


def clock_time_sources(runtime_inputs):
    """The runtime producer must expose one actual sampled long value."""
    return [row for row in runtime_inputs
            if row.get("type") == "long"
            and isinstance(row.get("name"), str)
            and row["name"].isidentifier()
            and isinstance(row.get("producer_value_ref"), str)
            and row["producer_value_ref"]]


def lower_clock_boundary_predicate(runtime_inputs, *, schedule_id, time_id):
    """Compile a model-selected, exact typed pair, refusing unbound values."""
    schedules = clock_schedule_sources(runtime_inputs)
    times = clock_time_sources(runtime_inputs)
    if (len([row for row in schedules if row.get("name") == schedule_id]) != 1
            or len([row for row in times if row.get("name") == time_id]) != 1
            or not isinstance(schedule_id, str) or not schedule_id.isidentifier()
            or not isinstance(time_id, str) or not time_id.isidentifier()
            or schedule_id == time_id):
        raise ValueError("CALLBACK_CLOCK_SCHEDULE_SOURCE_MISSING_OR_AMBIGUOUS")
    selected = next(row for row in schedules if row["name"] == schedule_id)
    if (selected.get("type") != "java.util.Map"
            or selected.get("key_types") != {
                "cycle_ticks": "long", "start_offsets": "java.util.List"
            }):
        raise ValueError("CALLBACK_CLOCK_SCHEDULE_ABI_UNVERIFIED")
    period = "((java.lang.Number) " + schedule_id + '.get("cycle_ticks")).longValue()'
    starts = "((java.util.List<?>) " + schedule_id + '.get("start_offsets"))'
    phase = "java.lang.Math.floorMod(" + time_id + ", " + period + ")"
    return starts + ".contains(java.lang.Long.valueOf(" + phase + "))"
