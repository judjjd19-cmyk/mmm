"""Seed exact host UI registrations and queue their source implementation first."""
from __future__ import annotations

import json
from copy import deepcopy
from collections import Counter

from .incremental_java_model import method_metadata
from .request_record_ownership import same_action_source, source_trigger_identity
from .source_ui_actions import source_ui_callback
from .source_occurrence_integrity import occurrence_family, ui_record_is_distinct


def _validated_callback(callback, *, package, parent):
    if not isinstance(callback, dict) or not isinstance(callback.get("source_ui_record"), dict):
        raise ValueError("SOURCE_UI_CALLBACK_RECORD_REQUIRED")
    record = callback["source_ui_record"]
    expected = {**source_ui_callback(record, package=package), "source_ui_record": record}
    parents = {parent} if isinstance(parent, str) else set(parent or ())
    if expected["source_requirement_id"] not in parents:
        raise ValueError("SOURCE_UI_CALLBACK_SOURCE_MISMATCH")
    if "parent_requirement_id" in callback:
        expected["parent_requirement_id"] = expected["source_requirement_id"]
    if callback != expected:
        raise ValueError("SOURCE_UI_CALLBACK_ABI_MISMATCH")
    return deepcopy(callback)


def validated_source_ui_callbacks(bindings, *, default_package):
    raw = bindings.get("source_ui_callbacks_json")
    if raw is None:
        return []
    try:
        rows = json.loads(raw)
        if not isinstance(rows, list):
            raise ValueError("expected a callback list")
        callbacks = [_validated_callback(row, package=bindings.get("source_ui_package_name", default_package),
                                        parent=(json.loads(bindings.get("source_group_requirements_json") or "[]")
                                                or bindings.get("parent_requirement_id"))) for row in rows]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("SOURCE_UI_CALLBACK_INVALID: " + str(exc)) from exc
    if len({row["action_id"] for row in callbacks}) != len(callbacks):
        raise ValueError("SOURCE_UI_CALLBACK_DUPLICATE")
    return callbacks


def _independent_occurrence(original, callback):
    # A user-described, distinct UI interaction cannot replace a world
    # trigger merely because the occurrence classifier has no category for
    # that particular event (for example periodic clock boundaries).
    original_trigger = str(original.get("trigger") or "").strip()
    selected_trigger = str(callback.get("trigger") or "").strip()
    return bool(
        occurrence_family(original)
        or (original.get("event_binding")
            and original["event_binding"] != callback["event_id"])
        or (original_trigger and selected_trigger
            and original_trigger != selected_trigger
            and ui_record_is_distinct(original, callback["source_ui_record"]))
    )


def _independent_state_reads(bindings, callback):
    # A UI predicate may read a canonical identifier explicitly named by the
    # original interaction. It does not inherit a world handler's write grant.
    shared = json.loads(bindings.get("shared_state_contract_json") or "{}")
    variables = shared.get("specification", {}).get("variables", ())
    from .source_ui_state_planning import declared_trigger_reads
    return declared_trigger_reads(callback["trigger"], (row["name"] for row in variables))


def _ui_behavior(original, callback, bindings, *, independent):
    record = callback["source_ui_record"]
    # A source-UI callback is an independent interaction, even when it shares
    # its requirement with an automatic world/tick behavior. Its actual trigger
    # and action are authoritative; inheriting the registrar's trigger/effects
    # silently turns an input handler into unrelated gameplay work.
    action = record["server_action"]
    ui_intent = str(action["intent"])
    ui_behavior = {
        "behavior_id": str(original.get("behavior_id") or "source_ui") + "." + callback["action_id"],
        "intent": ui_intent, "trigger": str(record["trigger"]),
        "effects": ui_intent, "source_requirement_id": record["source_requirement_id"],
        "requirement_id": record["source_requirement_id"],
        "source_quote": str(record["trigger"]),
        "original_ui_action_id": callback["action_id"],
        "parent_behavior_id": str(original.get("behavior_id") or ""),
    }
    if independent:
        ui_behavior["state_reads"] = _independent_state_reads(bindings, callback)
        ui_behavior["state_writes"] = []
    else:
        for key in ("state_reads", "state_writes", "runtime_state_reads", "runtime_state_writes"):
            if key in original:
                ui_behavior[key] = deepcopy(original[key])
    return ui_behavior


def source_owned_ui_work(bindings, behaviors, *, default_package):
    """Bind already-authored action ABI before considering an alternate hook."""
    callbacks = validated_source_ui_callbacks(bindings, default_package=default_package)
    from .source_ui_state_planning import validated_ui_plan_rows
    planned = validated_ui_plan_rows(bindings, callbacks, behaviors)
    if planned is not None:
        return {planned[row["action_id"]]["behavior_id"]:
                {**row, "provenance": "host_source_ui_action"} for row in callbacks}, []
    by_trigger = Counter(source_trigger_identity(row) for row in callbacks)
    events, additional = {}, []
    for callback in callbacks:
        record = callback["source_ui_record"]
        matches = [
            behavior for behavior in behaviors
            if not _independent_occurrence(behavior, callback)
            and same_action_source(
                {**behavior, "source_requirement_id": behavior.get("source_requirement_id")
                 or behavior.get("requirement_id")}, record)
        ]
        if len(matches) == 1 and by_trigger[source_trigger_identity(record)] == 1:
            behavior_id = matches[0]["behavior_id"]
        else:
            row = _ui_behavior({}, callback, bindings, independent=True)
            additional.append(row)
            behavior_id = row["behavior_id"]
        events[behavior_id] = {**callback, "provenance": "host_source_ui_action"}
    return events, additional


def _seed_callback(builder, registrar, callback, *, planned_behavior=None):
    record = callback["source_ui_record"]
    original = registrar["behavior"]
    independent = planned_behavior is None and _independent_occurrence(original, callback)
    bindings = getattr(builder, "spec", {}).get("bindings") or {}
    ui_behavior = (deepcopy(planned_behavior) if planned_behavior is not None else
                   _ui_behavior(original, callback, bindings, independent=independent))
    if independent:
        if not ui_record_is_distinct(original, record):
            raise ValueError("SOURCE_NATIVE_OCCURRENCE_UI_SUBSTITUTION: "
                             + str(original.get("behavior_id") or ""))
        ui_registrar = builder.new_method(
            owner=registrar["owner"], metadata=method_metadata(),
            name="registerSourceUi" + callback["action_id"].removeprefix("action_")[:12],
            purpose="Register separately specified source UI action: " + str(record["trigger"]),
            behavior=deepcopy(ui_behavior), reuse=False)
        ui_registrar["registrar"] = True
        registrar = ui_registrar
    selected_behavior = ui_behavior
    parameters = [{"type": typ, "name": name} for typ, name in zip(
        callback["parameters"], callback["parameter_names"], strict=True)]
    metadata = method_metadata(callback["return_type"], parameters)
    listener = builder.new_method(owner=registrar["owner"], metadata=metadata,
        purpose="Implement this original UI action's conditions and effects from its exact input mapping: "
                + str(callback["trigger"]), behavior=deepcopy(selected_behavior), reuse=False)
    listener["event"] = callback
    node = {"id": builder.allocate("n"), "op": "register", "event_owner": callback["event_owner"],
            "event_field": callback["event_field"], "handler": listener["name"]}
    registrar.setdefault("body", []).append(node)
    builder.history[node["id"]] = node
    return listener


def _select_source_ui_parent(registrars, callback):
    """Attach UI work to its original requirement, never an unrelated owner."""
    rid = callback["source_requirement_id"]
    scoped = [reg for reg in registrars if rid in {
        reg["behavior"].get("requirement_id"),
        reg["behavior"].get("source_requirement_id"),
    }]
    if not scoped:
        if len(registrars) != 1:
            raise ValueError("SOURCE_UI_CALLBACK_PARENT_UNBOUND: " + rid)
        scoped = registrars
    trigger = str(callback["trigger"]).strip().casefold()
    exact = [reg for reg in scoped if str(reg["behavior"].get("trigger") or "").strip().casefold() == trigger]
    if len(exact) == 1:
        return exact[0]
    non_physical = [reg for reg in scoped if not occurrence_family(reg["behavior"])]
    if len(non_physical) == 1:
        return non_physical[0]
    if len(scoped) == 1:
        return scoped[0]
    raise ValueError("SOURCE_UI_CALLBACK_PARENT_AMBIGUOUS: " + rid)


def seed_source_ui_callbacks(builder, *, initial=True) -> None:
    """Bind source-owned actions without asking the model to choose an event."""
    if not initial:
        return
    callbacks = validated_source_ui_callbacks(
        builder.spec.get("bindings") or {}, default_package=builder.program["package"],
    )
    if not callbacks:
        return
    registrars = [row for row in builder.program["members"] if row.get("registrar")]
    if not registrars:
        raise ValueError("SOURCE_UI_CALLBACK_REGISTRAR_REQUIRED")
    previous = builder.last_declaration
    from .source_ui_state_planning import validated_ui_plan_rows
    planned = validated_ui_plan_rows(builder.spec.get("bindings") or {}, callbacks,
                                    [row["behavior"] for row in registrars])
    if planned is None:
        listeners = [_seed_callback(builder, _select_source_ui_parent(registrars, callback), callback)
                     for callback in callbacks]
    else:
        by_owner = {row["behavior"]["behavior_id"]: row for row in registrars}
        listeners = [_seed_callback(builder, by_owner[planned[callback["action_id"]]["behavior_id"]],
                                    callback, planned_behavior=planned[callback["action_id"]])
                     for callback in callbacks]
    builder.last_declaration = previous
    for listener in reversed(listeners):
        builder.pending.remove(listener)
        builder.pending.appendleft(listener)


def source_owned_runtime_work(bindings, behaviors, package, context, contract_check):
    from .block_instance_sampling_plan import BINDING
    from .block_instance_sampling_runtime import materialized_sampling_events
    from .host_timed_block_operation import materialized_timer_owners
    events, extra = source_owned_ui_work(bindings, behaviors, default_package=package)
    if not bindings.get(BINDING):
        return events, extra
    sampled = materialized_sampling_events(bindings, behaviors, materialized_timer_owners(context or {}))
    if events.keys() & sampled.keys():
        raise ValueError("BLOCK_INSTANCE_SAMPLING_OCCURRENCE_CONFLICT")
    rows = {row["behavior_id"]: row for row in behaviors}
    for identity, event in sampled.items():
        if not contract_check(event, rows[identity]):
            raise ValueError("BLOCK_INSTANCE_SAMPLING_CALLBACK_OWNER_MISMATCH: " + identity)
    return {**events, **sampled}, extra
