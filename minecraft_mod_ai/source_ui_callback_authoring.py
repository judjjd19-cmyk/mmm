"""Seed exact host UI registrations and queue their source implementation first."""
from __future__ import annotations

import json
from copy import deepcopy

from .incremental_java_model import method_metadata
from .source_ui_actions import source_ui_callback
from .source_occurrence_integrity import occurrence_family, ui_record_is_distinct


def _validated_callback(callback, *, package, parent):
    if not isinstance(callback, dict) or not isinstance(callback.get("source_ui_record"), dict):
        raise ValueError("SOURCE_UI_CALLBACK_RECORD_REQUIRED")
    record = callback["source_ui_record"]
    expected = {**source_ui_callback(record, package=package), "source_ui_record": record}
    if not parent or expected["source_requirement_id"] != parent:
        raise ValueError("SOURCE_UI_CALLBACK_SOURCE_MISMATCH")
    if "parent_requirement_id" in callback:
        expected["parent_requirement_id"] = parent
    if callback != expected:
        raise ValueError("SOURCE_UI_CALLBACK_ABI_MISMATCH")
    return deepcopy(callback)


def _callbacks(builder):
    bindings = builder.spec.get("bindings") or {}
    raw = bindings.get("source_ui_callbacks_json")
    if raw is None:
        return []
    try:
        rows = json.loads(raw)
        if not isinstance(rows, list):
            raise ValueError("expected a callback list")
        callbacks = [_validated_callback(row, package=bindings.get("source_ui_package_name", builder.program["package"]),
                                        parent=bindings.get("parent_requirement_id")) for row in rows]
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("SOURCE_UI_CALLBACK_INVALID: " + str(exc)) from exc
    if len({row["action_id"] for row in callbacks}) != len(callbacks):
        raise ValueError("SOURCE_UI_CALLBACK_DUPLICATE")
    return callbacks


def _seed_callback(builder, registrar, callback):
    record = callback["source_ui_record"]
    # A physical occurrence has an independent Fabric listener to implement.
    # Do not certify that registrar merely by inserting a UI registration.
    original = registrar["behavior"]
    # A source-UI callback is an independent interaction, even when it shares
    # its requirement with an automatic world/tick behavior. Its actual trigger
    # and action are authoritative; inheriting the registrar's trigger/effects
    # silently turns an input handler into unrelated gameplay work.
    action = record["server_action"]
    ui_intent = str(action["intent"])
    ui_behavior = {
        "behavior_id": str(original.get("behavior_id") or "") + "." + callback["action_id"],
        "intent": ui_intent, "trigger": str(record["trigger"]),
        "effects": ui_intent, "source_requirement_id": record["source_requirement_id"],
        "source_quote": str(record["trigger"]),
        "original_ui_action_id": callback["action_id"],
        "parent_behavior_id": str(original.get("behavior_id") or ""),
    }
    # Retain the original feature's *available state API*, not its unrelated
    # trigger or state mutation instruction. This avoids losing the verified
    # state lookup catalog merely because the UI action has its own trigger.
    for key in ("state_reads", "state_writes", "runtime_state_reads", "runtime_state_writes"):
        if key in original:
            ui_behavior[key] = deepcopy(original[key])
    if occurrence_family(original):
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
    callbacks = _callbacks(builder)
    if not callbacks:
        return
    registrars = [row for row in builder.program["members"] if row.get("registrar")]
    if not registrars:
        raise ValueError("SOURCE_UI_CALLBACK_REGISTRAR_REQUIRED")
    previous = builder.last_declaration
    listeners = [_seed_callback(builder, _select_source_ui_parent(registrars, callback), callback)
                 for callback in callbacks]
    builder.last_declaration = previous
    for listener in reversed(listeners):
        builder.pending.remove(listener)
        builder.pending.appendleft(listener)
