"""Host-owned sampled value transitions, independent of gameplay features."""
from __future__ import annotations

import re
from collections.abc import Mapping

_SCALARS = frozenset({
    "boolean", "byte", "short", "char", "int", "long", "float", "double",
    "java.lang.Boolean", "java.lang.Byte", "java.lang.Short",
    "java.lang.Character", "java.lang.Integer", "java.lang.Long",
    "java.lang.Float", "java.lang.Double", "java.lang.String", "String",
    "java.util.UUID",
})
_OWNERS = frozenset({
    "net.minecraft.server.level.ServerLevel",
    "net.minecraft.server.world.ServerWorld",
    "net.minecraft.server.MinecraftServer",
})
_MODES = {
    "value_change": (True, False),
    "value_transition": (False, False),
    "guarded_value_change": (True, True),
    "guarded_value_transition": (False, True),
}
_IDENT = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_PREFIX = "__mmmSampleHistory"
_SNAPSHOT = "__mmmObservedSnapshot"


def snapshot_strategy(row):
    if not isinstance(row, Mapping) or not isinstance(row.get("name"), str):
        return None
    if not _IDENT.fullmatch(row["name"]):
        return None
    kind = row.get("type")
    if kind in _SCALARS:
        return "scalar"
    # Do not compare arbitrary mutable object graphs by identity.
    # Only a producer-certified stable membership collection is eligible.
    if row.get("snapshot_kind") == "stable_membership":
        return {"java.util.List": "list", "java.util.Set": "set"}.get(kind)
    return None


def _has_sampled_owner(event):
    from .block_instance_tick_abi import is_block_instance_tick
    params = event.get("parameters") or ()
    return bool(params and (params[0] in _OWNERS or is_block_instance_tick(event)))


def _snapshot_for_event(event, row):
    from .block_instance_tick_abi import is_block_instance_tick
    strategy = snapshot_strategy(row)
    if not is_block_instance_tick(event) or strategy in (None, "scalar"):
        return strategy
    # In-memory registered object identity cannot survive save/load. Only
    # a producer with an explicit stable scalar membership ABI can persist it.
    kinds = row.get("item_types", ())
    return strategy if kinds and all(kind in _SCALARS for kind in kinds) else None


def activation_options(event, runtime_inputs):
    params = event.get("parameters") or ()
    if not _has_sampled_owner(event):
        return {}
    result = {}
    for index, row in enumerate(runtime_inputs):
        strategy = _snapshot_for_event(event, row)
        if strategy is None:
            continue
        for mode, (initial, guarded) in _MODES.items():
            result[mode + "_" + str(index)] = {
                "name": row["name"], "type": row["type"],
                "observation": row.get("observation"),
                "producer_value_ref": row.get("producer_value_ref"),
                "snapshot_strategy": strategy, "owner_type": params[0],
                "apply_initial": initial, "guarded": guarded,
            }
    return result


def resolve_activation(mode, event, runtime_inputs):
    options = activation_options(event, runtime_inputs)
    if mode in options:
        return options[mode]
    if any(mode.startswith(prefix + "_") for prefix in _MODES):
        raise ValueError("CALLBACK_VALUE_TRANSITION_UNBOUND")
    return None


def history_field_name(suffix):
    if not isinstance(suffix, str) or not re.fullmatch(r"[a-f0-9]{20}", suffix):
        raise ValueError("CALLBACK_VALUE_TRANSITION_OWNER_INVALID")
    return _PREFIX + suffix


def _identifier(value):
    if not isinstance(value, str) or not _IDENT.fullmatch(value):
        raise ValueError("CALLBACK_VALUE_TRANSITION_IDENTIFIER_INVALID")
    return value


def _history(field):
    if not isinstance(field, str) or not re.fullmatch(_PREFIX + r"[a-f0-9]{20}", field):
        raise ValueError("CALLBACK_VALUE_TRANSITION_HISTORY_INVALID")
    return "this." + field


def render_history_field(field, owner_type):
    _history(field)
    if not isinstance(owner_type, str) or not re.fullmatch(
            r"[A-Za-z_$][A-Za-z0-9_$]*(?:\.[A-Za-z_$][A-Za-z0-9_$]*)*", owner_type):
        raise ValueError("CALLBACK_VALUE_TRANSITION_OWNER_INVALID")
    return (f"private final java.util.Map<{owner_type}, java.lang.Object> {field} = "
            "new java.util.WeakHashMap<>();")


def _persistent_snapshot(plan, name):
    registry = plan["instance_history"]["registry"]
    strategy = plan["snapshot_strategy"]
    if strategy == "scalar":
        return f"{registry}.snapshotInstanceValue({name})"
    if strategy in {"list", "set"}:
        unordered = str(strategy == "set").lower()
        return f"{registry}.snapshotInstanceMembers({name}, {unordered})"
    raise ValueError("BLOCK_INSTANCE_HISTORY_SNAPSHOT_UNSUPPORTED")


def _volatile_snapshot(plan, name):
    strategy = plan["snapshot_strategy"]
    if strategy == "scalar":
        return name
    copies = {"list": "java.util.List.copyOf", "set": "java.util.Set.copyOf"}
    if strategy not in copies:
        raise ValueError("CALLBACK_VALUE_TRANSITION_SNAPSHOT_INVALID")
    return f"({name} == null ? null : {copies[strategy]}({name}))"


def snapshot_expression(plan):
    name = _identifier(plan["name"])
    renderer = _persistent_snapshot if plan.get("instance_history") else _volatile_snapshot
    return renderer(plan, name)


def _snapshot_declaration(plan):
    kind = "String" if plan.get("instance_history") else "Object"
    return f"final java.lang.{kind} {_SNAPSHOT} = {snapshot_expression(plan)};"


def _history_access(plan, field, owner):
    owner = _identifier(owner)
    if plan.get("instance_history"):
        from .block_instance_history import instance_access
        read, write, _ = instance_access(plan["instance_history"], owner)
        return read + " != null", read, write
    history = _history(field)
    return (f"{history}.containsKey({owner})", f"{history}.get({owner})",
            f"{history}.put({owner}, ")


def _changed(plan, field, owner, snapshot):
    contains, read, _ = _history_access(plan, field, owner)
    return (f"(!({contains}) || "
            f"!java.util.Objects.equals({read}, {snapshot}))")


def render_value_predicate(plan, *, field, owner):
    if plan.get("guarded") is not False:
        raise ValueError("CALLBACK_VALUE_TRANSITION_GUARD_REQUIRED")
    return "return " + _changed(plan, field, owner, snapshot_expression(plan)) + ";"


def render_value_dispatch(plan, *, field, owner, condition, effect, arguments, after_success=""):
    """Sample before effect. Commit history only after successful effects."""
    contains, _, write = _history_access(plan, field, owner)
    owner, condition, effect = map(_identifier, (owner, condition, effect))
    names = [_identifier(name.strip()) for name in arguments.split(",")]
    if owner not in names or plan["name"] not in names or _SNAPSHOT in names:
        raise ValueError("CALLBACK_VALUE_TRANSITION_INPUT_MISSING")
    from .block_instance_history import instance_attempt_guard, render_instance_attempt
    guard = instance_attempt_guard(plan, owner)
    statements = ([guard] if guard else []) + [_snapshot_declaration(plan)]
    if plan.get("apply_initial") is False:
        statements.extend([
            f"if (!({contains})) {{",
            f"    {write}{_SNAPSHOT});",
            "    return;", "}",
        ])
    statements.append(f"if (!this.{condition}({arguments})) return;")
    if plan.get("guarded") is True:
        statements.append("if (!" + _changed(plan, field, owner, _SNAPSHOT) + ") return;")
    if guard:
        statements.extend(render_instance_attempt(plan, owner=owner,
            action=f"this.{effect}({arguments})", commit=f"{write}{_SNAPSHOT})",
            after_success=after_success))
    else:
        statements.extend([
            f"if (this.{effect}({arguments})) {{",
            f"    {write}{_SNAPSHOT});",
            *(["    " + after_success] if after_success else []),
            "}",
        ])
    return "\n".join(statements)
