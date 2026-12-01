"""Render post-effect signals from existing, host-compiled behavior handlers."""
from __future__ import annotations

import hashlib


def behavior_completion_callback(behavior, callback, *, owner):
    """Preserve the existing actor/input ABI; the host emits only on success."""
    if callback.get("type_parameters") or not behavior.get("trigger"):
        return None
    identity = str(behavior["behavior_id"])
    requirement = behavior.get("source_requirement_id") or behavior.get("requirement_id")
    if not requirement:
        return None
    nested = "MmmBehaviorDone" + hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
    event_owner = owner + "." + nested
    return {
        "event_id": event_owner + "#EVENT",
        "event_owner": event_owner, "event_field": "EVENT",
        "event_interface": event_owner + ".Listener",
        "method": "afterEffect", "return_type": "void",
        "parameters": list(callback["parameters"]), "throws": [], "type_parameters": [],
        "provenance": "host_behavior_success",
        "behavior_id": identity, "source_requirement_id": requirement,
        "trigger": behavior["trigger"], "original_event_id": callback["event_id"],
        "completed_effects": behavior.get("effects") or behavior.get("intent"),
    }


def completion_declaration(event):
    from .first_pass_java_declarations import callback_parameter_metadata
    nested = event["event_owner"].rsplit(".", 1)[-1]
    params = callback_parameter_metadata(event)
    declarations = ", ".join(row["type"] + " " + row["name"] for row in params)
    arguments = ", ".join(row["name"] for row in params)
    return f'''private static final class {nested} {{
    @FunctionalInterface
    private interface Listener {{ void afterEffect({declarations}); }}
    private static final net.fabricmc.fabric.api.event.Event<Listener> EVENT =
        net.fabricmc.fabric.api.event.EventFactory.createArrayBacked(
            Listener.class, listeners -> ({arguments}) -> {{
                for (Listener listener : listeners) listener.afterEffect({arguments});
            }});
}}'''


def completion_statement(event, arguments):
    nested = event["event_owner"].rsplit(".", 1)[-1]
    return nested + ".EVENT.invoker().afterEffect(" + arguments + ");"
