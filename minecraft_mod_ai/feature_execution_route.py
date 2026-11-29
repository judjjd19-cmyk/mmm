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
    callbacks: Sequence[Mapping[str, Any]], *, source_ui_events=None,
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

    def missing_sources_without_callback(behavior_id, names):
        # Without a real occurrence callback, every read still needs its own
        # source duty. A provisional authored value is no more executable
        # than a live getter until the source author materializes it.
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
    source_ui_events = source_ui_events or {}
    if set(source_ui_events) - {row.get("behavior_id") for row in behaviors}:
        raise ValueError("FEATURE_EXECUTION_UI_BEHAVIOR_UNKNOWN")
    source_join_required = False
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
        # An unverified read label may nevertheless resolve to a REAL getter
        # on this callback. Never allocate an authored-data producer before
        # checking all inspected getter paths; a false pending task would
        # survive after the later Java author uses that getter, leaving the
        # source-work graph permanently incomplete.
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
        ui = source_ui_events.get(behavior_id)
        if ui is not None:
            if (ui.get("provenance") != "host_source_ui_action"
                    or ui.get("source_requirement_id") != behavior.get("requirement_id")
                    or not ui.get("event_id") or explicit):
                raise ValueError("FEATURE_EXECUTION_UI_OWNER_DRIFT")
            source_join_required = True
        if not callbacks and ui is None:
            obligations.append({"behavior_id": behavior_id,
                                "reason": "no_inspected_callback",
                                "required_action": "implement and register an actual callback/mixin hook"})
            missing_sources_without_callback(behavior_id, read_names)
            continue
        # A real callback that exposes a player or world is not automatically
        # the occurrence of the requested action. In the captured production
        # failure, a damage event supplied a world object but never meant
        # 'player arrives at a new planet'. Apply the same original-trigger
        # admissibility to Typed Rule and source-owned Java routing.
        occurrence_callbacks = ([ui] if ui is not None else _event_candidates_for_occurrence(
            behavior, callbacks,
        ))
        if explicit:
            occurrence_callbacks = [event for event in occurrence_callbacks
                                    if event.get("event_id") == explicit]
            if not occurrence_callbacks:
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
            missing_sources_without_callback(behavior_id, read_names)
            continue
        try:
            eligible, _ = bind_runtime_sources(
                checked_behavior, runtime_bindings, planner,
                occurrence_callbacks,
            )
        except RuleMissingRuntimeProducer as error:
            # Missing on EVERY relevant event is a real producer job.
            # Present on different events but not on a SINGLE common
            # callback is instead a deferred callback/value JOIN. The
            # selected event determines precisely which names need source
            # authoring; do not create speculative producer tasks here.
            if any(row.get("reason") == "runtime_binding_namespace_conflict"
                   for row in error.missing):
                # A conflicting canonical/runtime namespace is not an absent
                # observer. Authoring a second value would duplicate authority.
                raise
            if all(row.get("reason") == "no_single_callback_supplies_required_sources"
                   for row in error.missing):
                source_join_required = True
            else:
                for missing in error.missing:
                    obligations.append({"behavior_id": behavior_id, **dict(missing)})
            continue
        if not explicit and not str(behavior.get("trigger") or "").strip():
            # No original observable occurrence: do not manufacture a hook.
            obligations.append({"behavior_id": behavior_id,
                                "reason": "occurrence_hook_not_owned",
                                "required_action": "bind a checked event or implement an owned hook"})
        elif not eligible:
            # This is a callback selection problem, not a value named after
            # a diagnostic. Resolve real inputs against the selected hook.
            source_join_required = True
        else:
            # Only all-required-reads on ONE inspected callback makes this
            # an eligible typed rule. Gameplay/effect execution still needs
            # independent compilation and runtime certification.
            if ui is None:
                grounded.append(behavior_id)
    return {
        "route": ("source_owned_java" if obligations or source_join_required
                  else "typed_rule"),
        "verified_behavior_ids": grounded,
        "producer_obligations": obligations,
    }
