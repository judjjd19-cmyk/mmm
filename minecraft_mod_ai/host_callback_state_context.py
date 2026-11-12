"""Bind canonical state to the world or actor on a verified server callback."""
from __future__ import annotations

import json

from .host_verified_callback_ops import _callback_parameters
from .java_operation_ir import parameter_types


def state_owners(section):
    return {row["name"]: row["owner"]
            for row in section.get("specification", {}).get("variables", ())}


_LEVELS = ("net.minecraft.server.level.ServerLevel", "net.minecraft.server.world.ServerWorld")
_PLAYERS = ("net.minecraft.server.level.ServerPlayer", "net.minecraft.server.network.ServerPlayerEntity")
_SOURCES = ("net.minecraft.commands.CommandSourceStack", "net.minecraft.server.command.ServerCommandSource")
_KEYS = ("net.minecraft.resources.ResourceKey", "net.minecraft.registry.RegistryKey")
_IDS = ("net.minecraft.resources.Identifier", "net.minecraft.resources.ResourceLocation",
        "net.minecraft.util.Identifier")


def _getter(api, kind, names, returns):
    members = api._member_options(kind)
    for name in names:
        for _, member in members:
            if (member["kind"] == "METHOD" and member.get("name") == name
                    and not member.get("static") and not member.get("throws")
                    and not parameter_types(member) and member.get("return_type") in returns):
                return name, member["return_type"]
    return None


def _identity(api, inputs, scope):
    types = _PLAYERS if scope == "player" else _LEVELS
    direct = [(kind, name) for kind, name in inputs if kind in types]
    sources = [(kind, name) for kind, name in inputs if kind in _SOURCES]
    if len(direct) > 1 or not direct and len(sources) != 1:
        return None
    if direct:
        kind, receiver = direct[0]
    else:
        kind, source = sources[0]
        methods = ("getPlayer",) if scope == "player" else ("getLevel", "getWorld")
        bridge = _getter(api, kind, methods, types)
        if bridge is None:
            return None
        method, kind = bridge
        receiver = f"{source}.{method}()"
    if scope == "player":
        uuid = _getter(api, kind, ("getUUID", "getUuid"), ("java.util.UUID",))
        return (receiver, f"{uuid[0]}()") if uuid else None
    key = _getter(api, kind, ("dimension", "getRegistryKey"), _KEYS)
    if key is None:
        return None
    identifier = _getter(api, key[1], ("identifier", "location", "getValue"), _IDS)
    return (receiver, f"{key[0]}().{identifier[0]}().toString()") if identifier else None


def bind_callback_state_context(frame, api, *, owners=None):
    behavior = frame.get("host_behavior_contract") or {}
    if owners is None:
        owners = {name: scope for contract in frame.get("host_state_access", ())
                  for name, scope in contract.get("state_owners", {}).items()}
    relevant = set(behavior.get("state_writes") or ()) | set(behavior.get("state_reads") or ())
    inputs = _callback_parameters(frame)
    contexts = {}
    for scope in sorted({owners[name] for name in relevant if name in owners}):
        if scope in {"world", "dimension", "player"}:
            identity = _identity(api, inputs, scope)
            if identity is not None:
                contexts[scope] = identity
    frame["host_callback_state_owners"] = owners
    frame["host_callback_state_contexts"] = contexts


def render_callback_state_context(frame):
    """Sample the real owner once, then use the same identity for every write."""
    contexts = frame.get("host_callback_state_contexts") or {}
    if not contexts:
        return [], "java.util.Map.of()"
    reserved = {name for _, name in _callback_parameters(frame)}

    def local(name):
        while name in reserved:
            name += "_"
        reserved.add(name)
        return name

    code, entries, receivers = [], [], {}
    for scope, (expression, getter) in contexts.items():
        receiver = receivers.get(expression)
        if receiver is None:
            receiver = receivers[expression] = local("__mmmStateOwner")
            code.extend([f"final var {receiver} = {expression};", f"if ({receiver} == null) return false;"])
        entries.append(f"java.util.Map.entry({json.dumps(scope)}, {receiver}.{getter})")
    context = local("__mmmStateContext")
    code.append(f"final var {context} = java.util.Map.<String, Object>ofEntries({', '.join(entries)});")
    return code, context
