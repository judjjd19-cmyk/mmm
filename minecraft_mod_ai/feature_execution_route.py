"""Capability-first execution ownership for authored Fabric behaviors.

Choose an implementation *before* rule model calls. An authored gameplay
concept is not a runtime producer merely because a planner labeled it
world_state. This module never promotes a guessed getter or callback to proof.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any


def _validated_runtime_names(value, *, access):
    """Never let a malformed small-model list become string characters or
    an unhashable entry before the capability/work graph can check it."""
    if value is None:
        return ()
    if not isinstance(value, (tuple, list)):
        raise ValueError("FEATURE_EXECUTION_RUNTIME_" + access + "_NAMES_INVALID")
    names = []
    seen = set()
    for name in value:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("FEATURE_EXECUTION_RUNTIME_" + access + "_NAME_INVALID")
        if name not in seen:
            names.append(name)
            seen.add(name)
    return tuple(names)


def select_feature_execution_route(
    behaviors: Sequence[Mapping[str, Any]],
    runtime_bindings: Mapping[str, Any],
    symbols: Mapping[str, Any],
    callbacks: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Return typed_rule only for completely grounded input/event contracts.

    All other features belong to the source author, which must implement real
    event/producer Java and pass target compilation. In particular, a free-form
    world-state label is never accepted as an inspected Java producer.
    """
    if not behaviors:
        raise ValueError("FEATURE_EXECUTION_BEHAVIORS_REQUIRED")
    from .host_rule_source_plan import RuntimeSourcePlanner, bind_runtime_sources
    from .host_rule_provenance import RuleMissingRuntimeProducer
    from .source_owned_hook import _event_candidates_for_occurrence
    from .source_runtime_values import required_live_runtime_reads

    def missing_sources_without_callback(behavior_id, names):
        # The authored configuration obligations are already recorded before
        # event inspection; add only LIVE receiver duties here.
        for state_name in names:
            if not isinstance(state_name, str) or not state_name.strip():
                raise ValueError("FEATURE_EXECUTION_RUNTIME_READ_NAME_INVALID")
            obligations.append({
                "behavior_id": behavior_id,
                "name": state_name,
                "reason": "no_inspected_semantic_source",
                "required_action": (
                    "After implementing an original-occurrence hook, derive "
                    "this read from a real inspected callback/world/input "
                    "producer; never invent a scalar or constant."
                ),
            })

    event_ids = {str(row.get("event_id") or "") for row in callbacks}
    planner = RuntimeSourcePlanner(symbols)
    obligations: list[dict[str, Any]] = []
    grounded: list[str] = []
    for behavior in behaviors:
        behavior_id = str(behavior.get("behavior_id") or "")
        if not behavior_id:
            raise ValueError("FEATURE_EXECUTION_BEHAVIOR_ID_REQUIRED")
        # A native runtime mutation is not a read-only observation.  Typed
        # Rule currently proves runtime inputs but does not prove that each
        # requested world/entity/item mutation was emitted. Route the whole
        # behavior to the host-owned mutation compiler instead of silently
        # accepting a rule that merely logs or reads the target.
        read_names = _validated_runtime_names(
            behavior.get("runtime_state_reads"), access="READ")
        write_names = _validated_runtime_names(
            behavior.get("runtime_state_writes"), access="WRITE")
        checked_behavior = {
            **behavior, "runtime_state_reads": read_names,
            "runtime_state_writes": write_names,
        }
        live_reads = required_live_runtime_reads(
            checked_behavior, runtime_bindings)
        live_set = set(live_reads)
        authored_reads = tuple(name for name in read_names if name not in live_set)
        for name in authored_reads:
            # A design-authored value is a producer job, not a vanilla getter
            # and not a condition for admissibility of an event callback.
            obligations.append({
                "behavior_id": behavior_id,
                "name": name,
                "reason": "no_inspected_semantic_source",
                "required_action": (
                    "materialize an actual typed read-only value from original "
                    "requirements and source-owned design data after binding "
                    "the real callback; never invent a live API or scalar"
                ),
            })
        for state_name in write_names:
            obligations.append({
                "behavior_id": behavior_id,
                "name": state_name,
                "reason": "runtime_mutation_requires_verified_effect",
                "required_action": (
                    "bind and execute a checked mutating method of the actual "
                    "Minecraft runtime owner for this state; a host scalar, "
                    "getter, local assignment or log is not a substitute"
                ),
            })
        explicit = str(behavior.get("event_binding") or "")
        if explicit and explicit not in event_ids:
            raise ValueError("FEATURE_EXECUTION_EXPLICIT_HOOK_NOT_INSPECTED: " + explicit)
        if not callbacks:
            obligations.append({"behavior_id": behavior_id,
                                "reason": "no_inspected_callback",
                                "required_action": "implement and register an actual callback/mixin hook"})
            missing_sources_without_callback(behavior_id, live_reads)
            continue
        # A real callback that exposes a player or world is not automatically
        # the occurrence of the requested action. In the captured production
        # failure, a damage event supplied a world object but never meant
        # 'player arrives at a new planet'. Apply the same original-trigger
        # admissibility to Typed Rule and source-owned Java routing.
        occurrence_callbacks = _event_candidates_for_occurrence(
            behavior, callbacks,
        )
        if explicit and explicit not in {
            str(event.get("event_id") or "") for event in occurrence_callbacks
        }:
            raise ValueError(
                "FEATURE_EXECUTION_EXPLICIT_HOOK_SEMANTIC_MISMATCH: " + explicit
            )
        if not occurrence_callbacks:
            obligations.append({
                "behavior_id": behavior_id,
                "reason": "occurrence_hook_not_owned",
                "required_action": (
                    "implement a source-owned occurrence from materialized "
                    "player interaction/world lifecycle source, not a "
                    "semantically unrelated Fabric callback"
                ),
            })
            missing_sources_without_callback(behavior_id, live_reads)
            continue
        try:
            live_requirement = {**checked_behavior, "runtime_state_reads": live_reads}
            eligible, _ = bind_runtime_sources(
                live_requirement, runtime_bindings, planner, occurrence_callbacks,
            )
        except RuleMissingRuntimeProducer as error:
            for missing in error.missing:
                obligations.append({"behavior_id": behavior_id, **dict(missing)})
            continue
        if explicit and not any(row.get("event_id") == explicit for row in eligible):
            obligations.append({"behavior_id": behavior_id,
                                "reason": "explicit_event_cannot_supply_runtime_reads",
                                "required_action": "implement a producer on the actual event owner"})
        elif not explicit and not str(behavior.get("trigger") or "").strip():
            # No original observable occurrence: do not manufacture a hook.
            obligations.append({"behavior_id": behavior_id,
                                "reason": "occurrence_hook_not_owned",
                                "required_action": "bind a checked event or implement an owned hook"})
        elif not eligible:
            obligations.append({"behavior_id": behavior_id,
                                "reason": "no_compatible_runtime_occurrence",
                                "required_action": "materialize a callback with real receiver inputs"})
        else:
            # All authored values still need materialized runtime producers.
            # A matching live callback cannot certify their implementation.
            if not authored_reads:
                grounded.append(behavior_id)
    return {
        "route": "source_owned_java" if obligations else "typed_rule",
        "verified_behavior_ids": grounded,
        "producer_obligations": obligations,
    }
