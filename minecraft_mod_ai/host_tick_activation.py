"""Determine sampling activation semantics from typed callback evidence.

The original requirement decides whether a sampled predicate means a rising
edge (once per false->true change) or a level (repeat on every true sample).
Neither method names nor prompt keywords are hard-coded into this decision.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping

from .fixed_template_generation import _validate_native_arguments
from .host_clock_schedule import CLOCK_SCHEDULE_CONTRACT
from .host_rule_observation import inspected_state_ticks
from .sampled_value_transition import activation_options


_ACTIVATION_SCHEMA = {
    "type": "object",
    "properties": {
        "activation": {
            "type": "string",
            "enum": ["on_rising_edge", "while_true", "SOURCE_UNRESOLVED"],
        },
    },
    "required": ["activation"], "additionalProperties": False,
}


def _sampled_event(selected_event):
    ticks = inspected_state_ticks([selected_event])
    # A host-planned Mixin into an inspected vanilla tick has the same sampled
    # recurrence semantics as a Fabric tick callback. Without this marker, a
    # calendar/change predicate that remains true can reapply its game effects
    # every tick. A normal custom interaction Mixin must NOT be reclassified.
    sampled_mixin = (
        selected_event.get("provenance") == "verified_source_site_mixin"
        and selected_event.get("sampled_state_tick") is True
        and isinstance(selected_event.get("source_site_ref"), str)
        and bool(selected_event["source_site_ref"])
    )
    from .block_instance_tick_abi import is_block_instance_tick
    return bool(ticks or sampled_mixin or is_block_instance_tick(selected_event))


def select_sampled_activation(router, behavior, selected_event, runtime_inputs):
    """Return a structurally bound mode without guessing from trigger words."""
    if not isinstance(selected_event, dict):
        raise ValueError("CALLBACK_SAMPLED_EVENT_UNVERIFIED")
    if not _sampled_event(selected_event):
        # A non-tick occurrence executes each time its actual event fires.
        return "while_true"
    from .block_instance_day_cadence import daily_mode
    mode = daily_mode(behavior, selected_event)
    if mode is not None:
        return mode
    runtime_inputs = () if runtime_inputs is None else runtime_inputs
    if (not isinstance(runtime_inputs, (list, tuple))
            or any(not isinstance(row, Mapping) for row in runtime_inputs)):
        raise ValueError("CALLBACK_SAMPLED_RUNTIME_INPUT_ABI_REQUIRED")
    if not runtime_inputs and not str(behavior.get("trigger") or "").strip():
        # No meaningful sampled predicate was specified.
        return "while_true"
    # Check each record BEFORE interpreting the clock contract. Previously an
    # incomplete schedule could bypass this check and fail later in Java body
    # authoring instead of at its source-work boundary.
    if any(not isinstance(row.get("name"), str)
           or not row.get("name") or not isinstance(row.get("type"), str)
           or not row.get("type") for row in runtime_inputs):
        raise ValueError("CALLBACK_SAMPLED_RUNTIME_INPUT_ABI_REQUIRED")
    # A sampled predicate may use only a verified callback receiver without
    # separate runtime-value inputs; it still needs explicit edge semantics.
    # A cyclic schedule specifies DISTINCT tick offsets. Adjacent offsets
    # remain separate events even when the boolean predicate never goes false.
    # Deduplicate by exact sampled tick ID, not by false->true transitions.
    if any(row.get("source_contract") == CLOCK_SCHEDULE_CONTRACT
           for row in runtime_inputs):
        return "once_per_sample_value"

    value_modes = activation_options(selected_event, runtime_inputs)
    schema = {
        **_ACTIVATION_SCHEMA,
        "properties": {"activation": {"type": "string", "enum": [
            *_ACTIVATION_SCHEMA["properties"]["activation"]["enum"][:-1],
            *value_modes, "SOURCE_UNRESOLVED",
        ]}},
    }
    context = {
        "value_transition_choices": value_modes,
        "original_source": behavior.get("source_quote"),
        "original_trigger": behavior.get("trigger"),
        "intended_effect": behavior.get("effects"),
        "verified_callback": {
            key: selected_event.get(key) for key in (
                "event_id", "event_field", "parameters", "return_type",
            )
        },
        "typed_runtime_inputs": [{
            key: row.get(key) for key in (
                "name", "type", "observation", "producer_value_ref",
                "source_contract",
            )
        } for row in runtime_inputs],
    }
    identity = hashlib.sha256(json.dumps(
        {"behavior_id": behavior.get("behavior_id"),
         "callback": selected_event.get("event_id"),
         "observations": context["typed_runtime_inputs"],
         "value_transition_choices": value_modes,
         "original_source": context["original_source"],
         "original_trigger": context["original_trigger"],
         "intended_effect": context["intended_effect"]},
        sort_keys=True, ensure_ascii=False, allow_nan=False,
    ).encode()).hexdigest()[:16]
    response = router.generate_structured_data(
        "planner", [
            {"role": "system", "content": (
                "Choose the activation semantics of one verified sampled "
                "occurrence. on_rising_edge executes on false->true; "
                "while_true executes on every true sample. The typed "
                "value_transition_choices bind a real observation to its "
                "owner: value_change applies the first value and subsequent "
                "different values; value_transition only records the first "
                "value, then applies changes. The guarded variants also "
                "require a separately authored predicate. An unguarded "
                "variant means the selected value comparison is the entire "
                "trigger. These modes compare with the last successfully "
                "applied snapshot (and retry unsuccessful effects). "
                "Select only an executable mode that preserves the whole "
                "original trigger and effect; otherwise SOURCE_UNRESOLVED."
            )},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ],
        data_name="source_sampled_activation_" + identity,
        parameters=schema,
    )
    mode = _validate_native_arguments(response, schema)["activation"]
    if mode == "SOURCE_UNRESOLVED":
        raise ValueError("CALLBACK_SAMPLED_ACTIVATION_SEMANTICS_REQUIRED")
    return mode
