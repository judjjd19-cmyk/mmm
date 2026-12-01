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
    nested = completion_class_name(identity)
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


def completion_class_name(behavior_id):
    return "MmmBehaviorDone" + hashlib.sha256(str(behavior_id).encode("utf-8")).hexdigest()[:20]


def read_completion_callback(project_root, entry):
    """Read the actual upstream compiled source ABI, never synthesize its inputs."""
    from pathlib import Path
    from .java_region_parser import _parse, _name, _text, _modifiers
    root = Path(project_root).resolve()
    path = (root / entry["path"]).resolve()
    if root not in path.parents or not path.is_file():
        raise ValueError("SOURCE_COMPLETION_PRODUCER_UNAVAILABLE: " + entry["path"])
    raw, tree = _parse(path.read_text(encoding="utf-8"))
    behavior = entry["behavior"]
    name = completion_class_name(behavior["behavior_id"])
    outer = next(node for node in tree.named_children if node.type == "class_declaration")
    nested = next((node for node in outer.child_by_field_name("body").named_children
                   if node.type == "class_declaration" and _name(node, raw) == name), None)
    if nested is None:
        raise ValueError("SOURCE_COMPLETION_PRODUCER_UNAVAILABLE: " + name)
    listener = next(node for node in nested.child_by_field_name("body").named_children
                    if node.type == "interface_declaration" and _name(node, raw) == "Listener")
    method = next(node for node in listener.child_by_field_name("body").named_children
                  if node.type == "method_declaration" and _name(node, raw) == "afterEffect")
    parameters = []
    for parameter in method.child_by_field_name("parameters").named_children:
        if parameter.type != "formal_parameter":
            continue
        parameters.append(_text(raw, parameter.child_by_field_name("type")))
    relative = path.relative_to(root).as_posix().split("/java/", 1)[1]
    owner = relative.removesuffix(".java").replace("/", ".")
    callback = {"parameters": parameters, "event_id": owner + "." + name + "#EVENT"}
    event = behavior_completion_callback(behavior, callback, owner=owner)
    # Imported signals are consumed by this file; their owner remains upstream.
    return event


def completion_declaration(event, *, exported=False):
    from .first_pass_java_declarations import callback_parameter_metadata
    nested = event["event_owner"].rsplit(".", 1)[-1]
    params = callback_parameter_metadata(event)
    declarations = ", ".join(row["type"] + " " + row["name"] for row in params)
    arguments = ", ".join(row["name"] for row in params)
    visibility = "public" if exported else "private"
    return f'''{visibility} static final class {nested} {{
    @FunctionalInterface
    {visibility} interface Listener {{ void afterEffect({declarations}); }}
    {visibility} static final net.fabricmc.fabric.api.event.Event<Listener> EVENT =
        net.fabricmc.fabric.api.event.EventFactory.createArrayBacked(
            Listener.class, listeners -> ({arguments}) -> {{
                for (Listener listener : listeners) listener.afterEffect({arguments});
            }});
}}'''


def completion_statement(event, arguments):
    nested = event["event_owner"].rsplit(".", 1)[-1]
    return nested + ".EVENT.invoker().afterEffect(" + arguments + ");"
