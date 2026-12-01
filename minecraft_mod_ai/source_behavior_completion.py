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


def cyclic_completion_edges(graph):
    """Find directed edges inside a strongly connected component."""
    def reaches(start, goal):
        pending, seen = [start], set()
        while pending:
            node = pending.pop()
            if node == goal:
                return True
            if node not in seen:
                seen.add(node)
                pending.extend(graph.get(node, ()))
        return False
    return {(owner, producer) for owner, dependencies in graph.items()
            for producer in dependencies if reaches(producer, owner)}


_BRIDGE_TYPES = {
    "player": "net.minecraft.server.level.ServerPlayer",
    "world": "net.minecraft.server.level.ServerLevel",
    "server": "net.minecraft.server.MinecraftServer",
}


def completion_bridge_scope(work, state_section):
    """Choose a stable execution context from actual state ownership."""
    owners = {row["name"]: row["owner"] for row in
              state_section.get("specification", {}).get("variables", ())}
    scopes = {owners.get(name) for name in work["state_names"]}
    if scopes & {"player", "team", "custom_team"} or "player" in work["recipients"]:
        return "player"
    if scopes & {"world", "dimension"}:
        return "world"
    return "server"


def bridge_callback(bridge, package):
    """Independent typed event declaration, shared by both runtime owners."""
    behavior, scope = bridge["behavior"], bridge["scope"]
    name = completion_class_name(behavior["behavior_id"]) + scope.title() + "Bridge"
    owner = package + "." + name
    return {"event_id": owner + "#EVENT", "event_owner": owner, "event_field": "EVENT",
            "event_interface": owner + ".Listener", "method": "afterEffect",
            "parameters": [_BRIDGE_TYPES[scope]], "return_type": "void",
            "throws": [], "type_parameters": [], "provenance": "host_behavior_success",
            "behavior_id": str(behavior["behavior_id"]),
            "source_requirement_id": behavior.get("source_requirement_id") or behavior["requirement_id"],
            "trigger": behavior["trigger"], "completed_effects": behavior.get("effects") or behavior.get("intent"),
            "completion_bridge": True}


def bridge_source(bridge, package):
    event = bridge_callback(bridge, package)
    name = event["event_owner"].rsplit(".", 1)[-1]
    kind = event["parameters"][0]
    relative = "src/main/java/" + event["event_owner"].replace(".", "/") + ".java"
    source = f"""package {package};

// MMM:SOURCE_COMPLETION_BRIDGE
public final class {name} {{
    private {name}() {{}}
    @FunctionalInterface
    public interface Listener {{ void afterEffect({kind} context); }}
    public static final net.fabricmc.fabric.api.event.Event<Listener> EVENT =
        net.fabricmc.fabric.api.event.EventFactory.createArrayBacked(
            Listener.class, listeners -> context -> {{
                for (Listener listener : listeners) listener.afterEffect(context);
            }});
}}
"""
    return relative, source


def materialize_completion_bridges(bridges, *, project_root, package):
    """Publish the independent declaration, not a placeholder feature class."""
    from pathlib import Path
    from .project_write_lock import project_write_lock
    from .source_owned_custom_event import _atomic_write
    root = Path(project_root).resolve()
    paths = []
    with project_write_lock(root):
        for bridge in bridges:
            relative, source = bridge_source(bridge, package)
            path = root / relative
            if not path.exists():
                _atomic_write(path, source)
            elif path.read_text(encoding="utf-8") != source:
                raise ValueError("SOURCE_COMPLETION_BRIDGE_OWNER_CONFLICT: " + relative)
            paths.append(relative)
    return list(dict.fromkeys(paths))


def bridge_argument(bridge, callback, api):
    """Project the actual callback receiver, never manufacture a player or world."""
    from .first_pass_java_declarations import callback_parameter_metadata
    from .host_callback_state_context import _identity, _getter, _receivers, _PLAYERS, _LEVELS, _SOURCES
    inputs = [(row["type"], row["name"]) for row in callback_parameter_metadata(callback)]
    scope = bridge["scope"]
    if scope in {"player", "world"}:
        resolved = _identity(api, inputs, scope)
        return resolved[0] if resolved else None
    server = _BRIDGE_TYPES["server"]
    direct = [name for kind, name in inputs if kind == server]
    if len(direct) == 1:
        return direct[0]
    if direct:
        return None
    candidates = []
    for kind, name in inputs:
        if kind in (*_PLAYERS, *_LEVELS, *_SOURCES):
            getter = _getter(api, kind, ("getServer", "server"), (server,))
            if getter:
                candidates.append(f"({name} == null ? null : {name}.{getter[0]}())")
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        level = _identity(api, inputs, "world")
        getter = _getter(api, _BRIDGE_TYPES["world"], ("getServer", "server"), (server,))
        if level and getter:
            receiver = level[0]
            return f"({receiver} == null ? null : {receiver}.{getter[0]}())"
    return None


def bridge_completion_statement(bridge, callback, *, api, package):
    expression = bridge_argument(bridge, callback, api)
    if expression is None:
        raise ValueError("SOURCE_COMPLETION_CONTEXT_UNAVAILABLE: " + bridge["behavior"]["behavior_id"])
    event = bridge_callback(bridge, package)
    return ("{ final var mmmCompletionContext = " + expression + "; "
            "if (mmmCompletionContext != null) " + event["event_owner"]
            + ".EVENT.invoker().afterEffect(mmmCompletionContext); }")


def group_cyclic_feature_jobs(graph):
    """Return stable component owners and the acyclic graph of real job units."""
    cyclic = cyclic_completion_edges(graph)
    groups = {}
    representatives = {}
    for owner in graph:
        if owner in representatives:
            continue
        members = {owner}
        pending = [owner]
        while pending:
            current = pending.pop()
            for candidate in graph[current]:
                if (current, candidate) in cyclic and candidate not in members:
                    members.add(candidate)
                    pending.append(candidate)
        ordered = tuple(key for key in graph if key in members)
        groups[owner] = ordered
        representatives.update({key: owner for key in ordered})
    dependencies = {owner: tuple(dict.fromkeys(
        representatives[target] for member in members for target in graph[member]
        if representatives[target] != owner))
        for owner, members in groups.items()}
    return groups, representatives, dependencies
